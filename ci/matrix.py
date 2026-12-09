#!/usr/bin/env python3
"""Turn build-matrix.yaml into GitHub Actions build matrices.

Commands:
  validate                     Check build-matrix.yaml for mistakes.
  list                         Print every image with its pins and frozen state.
  plan --mode MODE [...]       Select the images to build and write the tier1/tier2/tier3
                               JSON arrays to $GITHUB_OUTPUT (stdout when not in Actions).
  build-local TAG [...]        Build one image (optionally with its parents) for the local
                               platform and smoke-test it. Never pushes.

Plan modes:
  push      Images whose definition changed since --base-ref, plus their descendants.
  pr        Same selection, pushed to the staging registry under -pr<N> tags. When the PR
            changes the CI itself (CI_PATHS), the `canary` images are built too.
  schedule  Every non-frozen image (weekly rebuild for OS security fixes).
  dispatch  --images "all" or a comma-separated list of tags.

  --check-upstream fails the plan when an upstream image of a selected image is not on
  Docker Hub for every platform yet (Docker Hub publishes each architecture separately).

YAML is read with PyYAML when installed, otherwise with `yq -o=json`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MATRIX_FILE = "build-matrix.yaml"
# Changes here affect how every image is built and tested, but not what an image contains.
CI_PATHS = (".github/workflows/", "ci/")

# (matrix key, kind, tier)
TIERS = (
    ("base_images", "base", 1),
    ("standalone_images", "standalone", 1),
    ("php_images", "php", 2),
    ("php_node_images", "php-node", 3),
)
PARENT_KIND = {"php": "base", "php-node": "php"}
PIN_FIELD = {"base": "from", "php": "php", "php-node": "node"}
PIN_ARG = {"base": "FROM_IMAGE", "php": "PHP_IMAGE", "php-node": "NODE_IMAGE"}
ALLOWED_KEYS = {
    "base": {"distro", "from", "tags", "frozen", "platforms"},
    "standalone": {"dockerfile", "context", "smoke", "tags", "frozen", "platforms"},
    "php": {"base", "php", "tags", "frozen", "platforms", "skip_extensions"},
    "php-node": {"base", "node", "tags", "frozen", "platforms"},
}
DISTROS = ("alpine", "debian")
PIN_RE = re.compile(r"^[a-z0-9][a-z0-9._/-]*:[A-Za-z0-9._-]+$")
TAG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")


class MatrixError(Exception):
    pass


# ---------------------------------------------------------------------------
# Reading files from the working tree or from a git revision
# ---------------------------------------------------------------------------

def git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=check)


class Source:
    """Reads repository files from the working tree (rev=None) or a git revision."""

    def __init__(self, rev: str | None = None):
        self.rev = rev

    def read(self, path: str) -> bytes | None:
        if self.rev is None:
            p = ROOT / path
            return p.read_bytes() if p.is_file() else None
        r = subprocess.run(["git", "show", f"{self.rev}:{path}"], cwd=ROOT, capture_output=True)
        return r.stdout if r.returncode == 0 else None

    def files(self, directory: str) -> list[str]:
        if self.rev is None:
            r = git("ls-files", "--cached", "--others", "--exclude-standard", "--", directory, check=False)
        else:
            r = git("ls-tree", "-r", "--name-only", self.rev, "--", directory, check=False)
        return sorted(set(r.stdout.split())) if r.returncode == 0 else []


def parse_yaml(text: bytes) -> dict:
    try:
        import yaml  # type: ignore
    except ImportError:
        r = subprocess.run(["yq", "-o=json", ".", "-"], input=text, capture_output=True)
        if r.returncode != 0:
            raise MatrixError(f"yq could not parse {MATRIX_FILE}: {r.stderr.decode().strip()}")
        return json.loads(r.stdout)
    return yaml.safe_load(text)


def sha256(*parts: bytes | str) -> str:
    h = hashlib.sha256()
    for part in parts:
        h.update(part.encode() if isinstance(part, str) else part)
        h.update(b"\0")
    return h.hexdigest()


def canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------

@dataclass
class Image:
    kind: str
    tier: int
    entry: dict
    tags: list[str]
    frozen: bool
    platforms: list[str]
    distro: str = ""
    dockerfile: str = ""
    context: str = "."
    parent: "Image | None" = None
    children: list["Image"] = field(default_factory=list)
    own_hash: str = ""
    content_hash: str = ""

    @property
    def id(self) -> str:
        return self.tags[0]

    @property
    def repo(self) -> str:
        """Repository name under the registry namespace: php, alpine-base, rsync, ..."""
        return "php" if self.kind in ("php", "php-node") else self.tags[0].split(":", 1)[0]

    @property
    def slug(self) -> str:
        """Identifier safe for artifact names and staging tags."""
        tag = self.id.split(":", 1)[-1]
        return re.sub(r"[^A-Za-z0-9_.-]+", "-", f"{self.repo}-{tag}")

    @property
    def pin(self) -> str | None:
        return self.entry.get(PIN_FIELD[self.kind]) if self.kind in PIN_FIELD else None

    def tag_refs(self, registry: str) -> list[str]:
        if self.kind in ("php", "php-node"):
            return [f"{registry}/php:{t}" for t in self.tags]
        return [f"{registry}/{t}" for t in self.tags]

    def descendants(self) -> list["Image"]:
        out = []
        for child in self.children:
            out.append(child)
            out.extend(child.descendants())
        return out

    def ancestors(self) -> list["Image"]:
        """Root first."""
        return (self.parent.ancestors() + [self.parent]) if self.parent else []


def pin_version(pin: str | None) -> str:
    """php:8.4.28-fpm-alpine3.24 -> 8.4.28 ; node:22-alpine -> 22 ; '' when unknown."""
    if not pin or ":" not in pin:
        return ""
    m = re.match(r"^(\d+(?:\.\d+){0,2})", pin.split(":", 1)[1])
    return m.group(1) if m else ""


class Matrix:
    def __init__(self, data: dict, source: Source):
        self.errors: list[str] = []
        self.images: list[Image] = []
        self.by_id: dict[str, Image] = {}
        self.canary: list[Image] = []
        if not isinstance(data, dict):
            raise MatrixError(f"{MATRIX_FILE} is not a mapping")
        self.registry = str(data.get("registry", "")).rstrip("/")
        self.staging_registry = str(data.get("staging_registry", "ghcr.io")).rstrip("/")
        self.platforms = [str(p) for p in data.get("platforms") or []]
        if not self.registry:
            self.errors.append("`registry` is required")
        if not self.platforms:
            self.errors.append("`platforms` must list at least one platform")
        unknown_top = set(data) - {"registry", "staging_registry", "platforms", "canary"} - {k for k, _, _ in TIERS}
        if unknown_top:
            self.errors.append(f"unknown top-level keys: {', '.join(sorted(unknown_top))}")

        tier_ids: dict[str, dict[str, Image]] = {}
        for key, kind, tier in TIERS:
            tier_ids[kind] = {}
            for n, entry in enumerate(data.get(key) or []):
                where = f"{key}[{n}]"
                img = self._build(entry, kind, tier, where, tier_ids, source)
                if img is None:
                    continue
                self.images.append(img)
                tier_ids[kind][img.id] = img
                if img.id in self.by_id:
                    self.errors.append(f"{where}: id {img.id!r} is already used")
                self.by_id[img.id] = img
        self._check_unique_tags()
        self._resolve_canary(data.get("canary") or [])

    def _resolve_canary(self, names) -> None:
        if not isinstance(names, list):
            self.errors.append("`canary` must be a list of image tags")
            return
        for name in names:
            img = self.find(str(name))
            if img is None:
                self.errors.append(f"canary: no image has the tag {name!r}")
            elif img.frozen:
                self.errors.append(f"canary: {name!r} is frozen; pick a maintained image")
            elif img not in self.canary:
                self.canary.append(img)

    def _build(self, entry, kind, tier, where, tier_ids, source) -> Image | None:
        if not isinstance(entry, dict):
            self.errors.append(f"{where}: must be a mapping")
            return None
        unknown = set(entry) - ALLOWED_KEYS[kind]
        if unknown:
            self.errors.append(f"{where}: unknown keys {', '.join(sorted(unknown))}")
        tags = entry.get("tags")
        if not isinstance(tags, list) or not tags:
            self.errors.append(f"{where}: `tags` must be a non-empty list")
            return None
        bad = [t for t in tags if not isinstance(t, str)]
        if bad:
            self.errors.append(f"{where}: tags must be strings, quote {bad!r} (e.g. \"8.6\")")
            return None
        for t in tags:
            name = t.split(":", 1)[1] if kind in ("base", "standalone") and ":" in t else t
            if kind in ("base", "standalone") and ":" not in t:
                self.errors.append(f"{where}: tag {t!r} must be <repository>:<tag>")
            elif not TAG_RE.match(name):
                self.errors.append(f"{where}: {t!r} is not a valid Docker tag")
        platforms = entry.get("platforms") or self.platforms
        img = Image(kind=kind, tier=tier, entry=entry, tags=list(tags),
                    frozen=bool(entry.get("frozen", False)), platforms=[str(p) for p in platforms])

        pin = img.pin
        if kind in PIN_FIELD and (not isinstance(pin, str) or not PIN_RE.match(pin)):
            self.errors.append(f"{where}: `{PIN_FIELD[kind]}` must be an image reference like name:tag, got {pin!r}")
        if kind in PIN_FIELD and "frozen" in entry:
            # renovate.json skips a pin when the very next line is `frozen: true`.
            keys, pin_key = list(entry), PIN_FIELD[kind]
            if pin_key in keys and keys.index("frozen") != keys.index(pin_key) + 1:
                self.errors.append(f"{where}: put `frozen:` on the line right after `{PIN_FIELD[kind]}:` "
                                   "(Renovate relies on that to skip frozen pins)")

        if kind == "base":
            img.distro = str(entry.get("distro", ""))
            if img.distro not in DISTROS:
                self.errors.append(f"{where}: `distro` must be one of {', '.join(DISTROS)}")
            elif isinstance(pin, str) and not pin.startswith(f"{img.distro}:"):
                self.errors.append(f"{where}: `from` should be a {img.distro} image, got {pin!r}")
            img.dockerfile = f"Dockerfile.{img.distro}-base"
        elif kind == "standalone":
            img.dockerfile = str(entry.get("dockerfile", ""))
            img.context = str(entry.get("context", "."))
            if not entry.get("smoke"):
                self.errors.append(f"{where}: `smoke` (a shell command run in the image) is required")
        else:
            parent_id = entry.get("base")
            parent = tier_ids[PARENT_KIND[kind]].get(str(parent_id)) if parent_id is not None else None
            if parent is None:
                self.errors.append(f"{where}: `base: {parent_id!r}` does not match the first tag of any "
                                   f"{PARENT_KIND[kind]} image")
                return img
            img.parent = parent
            parent.children.append(img)
            img.distro = parent.distro
            img.dockerfile = f"Dockerfile.{img.distro}-{kind}"
            if parent.frozen and not img.frozen:
                self.errors.append(f"{where}: parent {parent.id!r} is frozen, so this image must be frozen too")
            if isinstance(pin, str) and img.distro and (("alpine" in pin) != (img.distro == "alpine")):
                self.errors.append(f"{where}: `{PIN_FIELD[kind]}: {pin}` does not match the parent's "
                                   f"distro ({img.distro})")

        if kind == "php" and "skip_extensions" in entry and not isinstance(entry["skip_extensions"], list):
            self.errors.append(f"{where}: `skip_extensions` must be a list")

        # Fingerprints: own build inputs, then chained with the parent's.
        dockerfile_bytes = source.read(img.dockerfile) if img.dockerfile else None
        if dockerfile_bytes is None:
            self.errors.append(f"{where}: Dockerfile {img.dockerfile!r} not found")
            dockerfile_bytes = b""
        context_parts: list[bytes | str] = []
        if kind == "standalone":
            files = source.files(img.context)
            if not files:
                self.errors.append(f"{where}: context directory {img.context!r} is empty or missing")
            for f in files:
                context_parts += [f, source.read(f) or b""]
        img.own_hash = sha256(canonical({"kind": kind, "pin": pin, "platforms": img.platforms}),
                              dockerfile_bytes, *context_parts)
        img.content_hash = sha256(img.own_hash, img.parent.content_hash if img.parent else "")
        return img

    def _check_unique_tags(self) -> None:
        seen: dict[str, str] = {}
        for img in self.images:
            for ref in img.tag_refs(self.registry):
                if ref in seen:
                    self.errors.append(f"tag {ref} is published by both {seen[ref]!r} and {img.id!r}")
                seen[ref] = img.id

    def find(self, name: str) -> Image | None:
        name = name.strip()
        for img in self.images:
            if name in img.tags or name == img.slug or name in img.tag_refs(self.registry):
                return img
            if img.kind in ("php", "php-node") and name in (f"php:{t}" for t in img.tags):
                return img
        return None


def load(source: Source) -> Matrix:
    text = source.read(MATRIX_FILE)
    if text is None:
        raise MatrixError(f"{MATRIX_FILE} not found" + (f" at {source.rev}" if source.rev else ""))
    return Matrix(parse_yaml(text), source)


def load_valid() -> Matrix:
    m = load(Source())
    if m.errors:
        raise MatrixError("build-matrix.yaml is invalid:\n  - " + "\n  - ".join(m.errors))
    return m


# ---------------------------------------------------------------------------
# Selection
# ---------------------------------------------------------------------------

def select_all(m: Matrix, include_frozen: bool) -> set[str]:
    return {i.id for i in m.images if include_frozen or not i.frozen}


def resolve_baseline(base_ref: str | None) -> tuple[Matrix | None, str]:
    """Return the matrix at base_ref, or None (= build everything) with the reason."""
    if not base_ref or set(base_ref) == {"0"}:
        return None, "no baseline commit"
    rev = git("rev-parse", "--verify", "--quiet", f"{base_ref}^{{commit}}", check=False)
    if rev.returncode != 0:
        return None, f"baseline {base_ref} is not in this clone"
    sha = rev.stdout.strip()
    if git("merge-base", "--is-ancestor", sha, "HEAD", check=False).returncode != 0:
        return None, f"baseline {sha[:12]} is not an ancestor of HEAD"
    try:
        old = load(Source(sha))
    except MatrixError as e:
        return None, f"baseline {sha[:12]}: {e}"
    if old.errors:
        return None, f"baseline {sha[:12]} has an incompatible {MATRIX_FILE}"
    return old, f"changes since {sha[:12]}"


def select_changed(new: Matrix, old: Matrix) -> set[str]:
    selected = set()
    for img in new.images:
        prev = old.by_id.get(img.id)
        entry_changed = prev is None or prev.kind != img.kind or canonical(prev.entry) != canonical(img.entry)
        if img.frozen:
            # Frozen images rebuild only when their own entry is edited.
            if entry_changed:
                selected.add(img.id)
            continue
        if (entry_changed
                or prev.content_hash != img.content_hash
                or prev.tag_refs(old.registry) != img.tag_refs(new.registry)):
            selected.add(img.id)
    return selected


def changed_ci_files(base_ref: str) -> list[str]:
    r = git("diff", "--name-only", base_ref, "HEAD", "--", *CI_PATHS, check=False)
    return r.stdout.split() if r.returncode == 0 else []


def select_named(m: Matrix, names: list[str], include_frozen: bool, with_children: bool) -> set[str]:
    if [n.lower() for n in names] == ["all"]:
        return select_all(m, include_frozen)
    selected = set()
    for name in names:
        img = m.find(name)
        if img is None:
            raise MatrixError(f"no image has the tag {name!r}")
        selected.add(img.id)  # named explicitly: built even when frozen
        if with_children:
            selected.update(d.id for d in img.descendants() if include_frozen or not d.frozen)
    return selected


# ---------------------------------------------------------------------------
# Upstream availability (Docker Hub publishes each architecture separately)
# ---------------------------------------------------------------------------

HUB_TAG_URL = "https://hub.docker.com/v2/repositories/{repo}/tags/{tag}"
FROM_RE = re.compile(r"^\s*FROM\s+(?:--platform=\S+\s+)?(\S+)", re.IGNORECASE | re.MULTILINE)


def upstream_refs(img: Image) -> list[str]:
    """The pinned upstream images an image is built from."""
    refs = [img.pin] if img.kind in PIN_FIELD and img.pin else []
    if img.kind == "standalone":
        text = (Source().read(img.dockerfile) or b"").decode()
        refs += [r for r in FROM_RE.findall(text) if "$" not in r]
    return refs


def hub_repo_tag(ref: str) -> tuple[str, str] | None:
    """Docker Hub repository and tag of an image reference; None for other registries."""
    name, _, tag = ref.rpartition(":")
    if not name or "/" in tag or "@" in ref:
        return None
    first = name.split("/", 1)[0]
    if "/" in name and ("." in first or ":" in first or first == "localhost"):
        if first not in ("docker.io", "index.docker.io"):
            return None
        name = name.split("/", 1)[1]
    return (name if "/" in name else f"library/{name}"), tag


def hub_platforms(repo: str, tag: str) -> set[str] | None:
    """Platforms Docker Hub lists for repo:tag (empty if the tag doesn't exist), None if unknown."""
    req = urllib.request.Request(HUB_TAG_URL.format(repo=repo, tag=tag),
                                 headers={"User-Agent": "docker-ci-matrix"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        return set() if e.code == 404 else None
    except (urllib.error.URLError, TimeoutError, ValueError):
        return None
    platforms = set()
    for image in data.get("images") or []:
        os_, arch = image.get("os"), image.get("architecture")
        if os_ and arch and arch != "unknown":  # "unknown" entries are attestations
            platforms.add(f"{os_}/{arch}")
            if image.get("variant"):
                platforms.add(f"{os_}/{arch}/{image['variant']}")
    return platforms


def check_upstream(m: Matrix, selected: set[str]) -> list[str]:
    """Upstream images of the selected images that are missing on Docker Hub or lack a platform."""
    needed: dict[str, set[str]] = {}
    for img in m.images:
        if img.id in selected:
            for ref in upstream_refs(img):
                needed.setdefault(ref, set()).update(img.platforms)
    problems = []
    for ref, platforms in sorted(needed.items()):
        hub = hub_repo_tag(ref)
        if hub is None:
            continue
        found = hub_platforms(*hub)
        if found is None:
            annotate("warning", f"Could not check {ref} on Docker Hub; building anyway")
        elif not found:
            problems.append(f"{ref} does not exist on Docker Hub")
        elif missing := sorted(p for p in platforms if p not in found):
            have = ", ".join(sorted(p for p in found if p.count("/") == 1)) or "nothing"
            problems.append(f"{ref} is not on Docker Hub for {', '.join(missing)} yet (it has {have})")
    return problems


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

UPSTREAM_HINT = ("Nothing was built. Docker Hub publishes each architecture separately, often hours "
                 "apart. Re-run this workflow (Re-run failed jobs) once every platform is out.")


def annotate(level: str, message: str) -> None:
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::{level}::{message}")
    else:
        print(f"{level}: {message}", file=sys.stderr)


def build_item(m: Matrix, img: Image, selected: set[str], staging: str | None, pr: str | None) -> dict:
    def ref(i: Image) -> str:
        if staging and i.id in selected:
            return f"{staging}:{i.slug}-pr{pr}"
        return i.tag_refs(m.registry)[0]

    if staging:
        repo, tags = staging, [ref(img)]
    else:
        repo, tags = f"{m.registry}/{img.repo}", img.tag_refs(m.registry)

    args = {}
    if img.kind in PIN_ARG:
        args[PIN_ARG[img.kind]] = img.pin
    if img.parent:
        args["BASE_IMAGE"] = ref(img.parent)

    php_entry = img if img.kind == "php" else img.parent if img.kind == "php-node" else None
    return {
        "id": img.id,
        "slug": img.slug,
        "kind": img.kind,
        "frozen": img.frozen,
        "dockerfile": img.dockerfile,
        "context": img.context,
        "repo": repo,
        "tags": "\n".join(tags),
        "build_args": "\n".join(f"{k}={v}" for k, v in args.items()),
        "platforms": img.platforms,
        "expect_php": pin_version(php_entry.pin) if php_entry else "",
        "expect_node": pin_version(img.pin) if img.kind == "php-node" else "",
        "skip_extensions": " ".join(map(str, php_entry.entry.get("skip_extensions", []))) if php_entry else "",
        "smoke": str(img.entry.get("smoke", "")) if img.kind == "standalone" else "",
    }


def write_outputs(outputs: dict[str, str]) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            for k, v in outputs.items():
                fh.write(f"{k}={v}\n")
    else:
        for k, v in outputs.items():
            print(f"{k}={v}")


def write_summary(m: Matrix, selected: set[str], reason: str, items: list[dict],
                  problems: list[str]) -> None:
    lines = []
    if problems:
        lines += ["### Upstream images not ready", ""]
        lines += [f"- {p}" for p in problems]
        lines += ["", UPSTREAM_HINT, ""]
    lines += [f"### Images to build: {len(items)}", "", f"Selection: {reason}", ""]
    if items:
        lines += ["| Tier | Image | Upstream | Tags |", "|---|---|---|---|"]
        for item in items:
            img = m.by_id[item["id"]]
            frozen = " (frozen)" if img.frozen else ""
            tags = "<br>".join(item["tags"].splitlines())
            lines.append(f"| {img.tier} | `{img.id}`{frozen} | `{img.pin or img.dockerfile}` | {tags} |")
    text = "\n".join(lines) + "\n"
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(text)
    print(text, file=sys.stderr)


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def cmd_validate(_args) -> int:
    m = load(Source())
    if m.errors:
        print("build-matrix.yaml is invalid:", file=sys.stderr)
        for e in m.errors:
            print(f"  - {e}", file=sys.stderr)
        return 1
    frozen = sum(i.frozen for i in m.images)
    print(f"build-matrix.yaml OK: {len(m.images)} images ({len(m.images) - frozen} active, {frozen} frozen)")
    return 0


def cmd_list(args) -> int:
    m = load_valid()
    for img in m.images:
        if img.frozen and not args.all:
            continue
        flag = "frozen" if img.frozen else "active"
        print(f"{img.tier}  {img.kind:<10} {flag:<6}  {img.id:<22} {img.pin or img.dockerfile}")
    return 0


def cmd_plan(args) -> int:
    m = load_valid()
    if args.mode in ("push", "pr"):
        old, reason = resolve_baseline(args.base_ref)
        selected = select_changed(m, old) if old else select_all(m, include_frozen=False)
        if old is None:
            reason += ": building every non-frozen image"
        elif args.mode == "pr":
            ci_files = changed_ci_files(args.base_ref)
            if ci_files:
                selected |= {img.id for img in m.canary}
                shown = ", ".join(ci_files[:3]) + (", ..." if len(ci_files) > 3 else "")
                reason += f"; the CI changed ({shown}), so the canary images are built too"
    elif args.mode == "schedule":
        selected, reason = select_all(m, include_frozen=False), "scheduled rebuild of every non-frozen image"
    else:
        names = [n for n in re.split(r"[,\s]+", args.images or "all") if n]
        selected = select_named(m, names, args.include_frozen, args.with_children)
        reason = f"manual run: {', '.join(names)}"

    staging = None
    if args.mode == "pr":
        if not args.pr or not args.repository:
            raise MatrixError("--mode pr needs --pr and --repository")
        staging = f"{m.staging_registry}/{args.repository.lower()}-staging"

    items = [build_item(m, img, selected, staging, args.pr) for img in m.images if img.id in selected]
    outputs = {}
    for tier in (1, 2, 3):
        outputs[f"tier{tier}"] = json.dumps([i for i in items if m.by_id[i["id"]].tier == tier],
                                            separators=(",", ":"))
    outputs["count"] = str(len(items))
    problems = check_upstream(m, selected) if args.check_upstream else []
    write_outputs(outputs)
    write_summary(m, selected, reason, items, problems)
    if problems:
        for p in problems:
            annotate("error", p)
        annotate("error", UPSTREAM_HINT)
        return 1
    return 0


def host_platform() -> str:
    arch = subprocess.run(["docker", "version", "--format", "{{.Server.Arch}}"],
                          capture_output=True, text=True, check=True).stdout.strip()
    return f"linux/{arch}"


def cmd_build_local(args) -> int:
    m = load_valid()
    target = m.find(args.tag)
    if target is None:
        raise MatrixError(f"no image has the tag {args.tag!r}")
    chain = (target.ancestors() if args.with_parents else []) + [target]
    platform = args.platform or host_platform()
    # The docker driver sees locally built images, so children can build FROM a parent
    # built in a previous step. A docker-container builder would pull it from the registry.
    builder = args.builder or subprocess.run(["docker", "context", "show"], capture_output=True,
                                             text=True, check=True).stdout.strip()
    for img in chain:
        item = build_item(m, img, set(), None, None)
        cmd = ["docker", "buildx", "build", "--builder", builder, "--platform", platform, "--load",
               "-f", str(ROOT / img.dockerfile)]
        for tag in item["tags"].splitlines():
            cmd += ["-t", tag]
        for arg in item["build_args"].splitlines():
            cmd += ["--build-arg", arg]
        cmd.append(str(ROOT / img.context))
        print(f"\n==> Building {img.id} for {platform}\n    {shlex.join(cmd)}", file=sys.stderr)
        if not args.dry_run:
            subprocess.run(cmd, check=True)
        if args.no_test:
            continue
        env = {**os.environ, "PLATFORM": platform, "EXPECT_PHP": item["expect_php"],
               "EXPECT_NODE": item["expect_node"], "SKIP_EXTENSIONS": item["skip_extensions"],
               "SMOKE": item["smoke"]}
        test = [str(ROOT / "ci" / "smoke-test.sh"), item["tags"].splitlines()[0], img.kind]
        print(f"==> Smoke test {img.id}", file=sys.stderr)
        if not args.dry_run:
            subprocess.run(test, check=True, env=env)
    return 0


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("validate", help="check build-matrix.yaml").set_defaults(func=cmd_validate)

    lp = sub.add_parser("list", help="print images")
    lp.add_argument("--all", action="store_true", help="include frozen images")
    lp.set_defaults(func=cmd_list)

    pp = sub.add_parser("plan", help="select images and emit GitHub Actions matrices")
    pp.add_argument("--mode", required=True, choices=["push", "pr", "schedule", "dispatch"])
    pp.add_argument("--base-ref", help="push/pr: commit to compare against")
    pp.add_argument("--images", help="dispatch: 'all' or comma-separated tags")
    pp.add_argument("--include-frozen", action="store_true", help="dispatch: also build frozen images")
    pp.add_argument("--with-children", action="store_true", help="dispatch: also build descendants")
    pp.add_argument("--pr", help="pr: pull request number")
    pp.add_argument("--repository", help="pr: owner/repo, for the staging registry path")
    pp.add_argument("--check-upstream", action="store_true",
                    help="fail if an upstream image is not on Docker Hub for every platform yet")
    pp.set_defaults(func=cmd_plan)

    bp = sub.add_parser("build-local", help="build one image locally and smoke-test it (no push)")
    bp.add_argument("tag")
    bp.add_argument("--with-parents", action="store_true", help="build the parent images locally first")
    bp.add_argument("--platform", help="default: the Docker host's platform")
    bp.add_argument("--builder", help="buildx builder (default: the docker driver of the current context)")
    bp.add_argument("--no-test", action="store_true", help="skip the smoke test")
    bp.add_argument("--dry-run", action="store_true", help="print the commands only")
    bp.set_defaults(func=cmd_build_local)

    args = p.parse_args(argv)
    try:
        return args.func(args)
    except MatrixError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as e:
        print(f"error: command failed ({e.returncode}): {shlex.join(map(str, e.cmd))}", file=sys.stderr)
        return e.returncode or 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
