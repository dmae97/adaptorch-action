"""Static cross-module coupling graph and topological review planner (stdlib only).

Builds a dependency-first review plan strictly from touched code modules and local
import declarations. Contains zero proprietary engine algorithms, learned weights,
or source-code payloads (Zero-Source safe).
"""

from __future__ import annotations

import ast
import posixpath
import re
from dataclasses import dataclass
from pathlib import Path

from git_diff import FileStat, GitDiffBundle

MAX_INSPECTED_FILES = 100
MAX_FILE_BYTES = 262_144

_JS_EXTS = frozenset({".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"})
_JS_IMPORT_RE = re.compile(
    r"""(?:\bfrom\s+|\brequire\s*\(\s*|\bimport\s*\(\s*)["']([^"'\n]+)["']"""
)
_GO_IMPORT_SINGLE_RE = re.compile(r'^\s*import\s+(?:[A-Za-z0-9_.]+\s+)?"([^"\n]+)"', re.MULTILINE)
_GO_IMPORT_BLOCK_RE = re.compile(r"\bimport\s*\((.*?)\)", re.DOTALL)
_GO_IMPORT_ENTRY_RE = re.compile(r'"([^"\n]+)"')
_RUST_USE_RE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?use\s+(?:crate|super)::([A-Za-z0-9_]+)", re.MULTILINE)
_RUST_USE_BRACED_RE = re.compile(
    r"^\s*(?:pub(?:\([^)]*\))?\s+)?use\s+(?:crate|super)::\{([^}]+)\}",
    re.MULTILINE | re.DOTALL,
)
_RUST_MOD_DECL_RE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?mod\s+([A-Za-z0-9_]+)\s*;", re.MULTILINE)
_JS_EXPORT_RE = re.compile(
    r"^\s*export\s+(?:default\s+)?(?:async\s+)?(?:function|class|const|let|type|interface|enum)\b",
    re.MULTILINE,
)
_RUST_PUB_EXPORT_RE = re.compile(
    r"^\s*pub(?:\([^)]*\))?\s+(?:async\s+)?(?:fn|struct|enum|trait|type)\b",
    re.MULTILINE,
)
_GO_EXPORT_RE = re.compile(
    r"^\s*(?:func\s+(?:\([^)]+\)\s+)?[A-Z]\w*|type\s+[A-Z]\w*)",
    re.MULTILINE,
)
_CAMEL_SPLIT_RE = re.compile(r"([a-z0-9])([A-Z])")
_SENSITIVE_DOMAIN_RE = re.compile(
    r"(?:^|[/._-])(?:auth|authn|authz|identity|oauth|sso|rbac|security|crypto|"
    r"secret|token|billing|payment|payments|stripe|checkout|migration|migrations|"
    r"deploy|terraform|k8s|helm|workflow|ci)(?:$|[/._-])",
    re.IGNORECASE,
)


def top_level_module(rel_path: str) -> str:
    """Map a repository-relative path to its canonical code module label."""
    parts = Path(rel_path).parts
    if len(parts) <= 1:
        return "(root)"
    if parts[0] in {"src", "packages", "apps", "lib", "services"} and len(parts) >= 3:
        return f"{parts[0]}/{parts[1]}"
    return parts[0]


def _is_blast_radius_item(item: FileStat) -> bool:
    if item.is_test or item.role in {"test", "docs"}:
        return False
    return top_level_module(item.path) != "(root)"


def extract_modules(bundle: GitDiffBundle) -> tuple[str, ...]:
    """Return sorted code module names touched in *bundle* (excluding tests and docs)."""
    seen: dict[str, None] = {}
    items = bundle.all_files if bundle.all_files else bundle.top_files
    if items:
        for item in items:
            if _is_blast_radius_item(item):
                seen[top_level_module(item.path)] = None
        if seen:
            return tuple(sorted(seen.keys()))
        for item in items:
            if not item.is_test and item.role != "docs":
                seen[top_level_module(item.path)] = None
        return tuple(sorted(seen.keys()))

    for line in bundle.stat_text.splitlines():
        if not line.startswith("- ") or line.startswith("- ..."):
            continue
        path_part = line[2:].rsplit(" (+", 1)[0].strip()
        if path_part:
            seen[top_level_module(path_part)] = None
    return tuple(sorted(seen.keys()))


@dataclass(frozen=True, slots=True)
class ModuleGraph:
    """Zero-Source dependency graph and review wave plan across touched modules."""

    modules: tuple[str, ...]
    edges: tuple[tuple[str, str], ...]
    waves: tuple[tuple[str, ...], ...]
    cycles: tuple[tuple[str, ...], ...]
    coupling_density: float
    review_priority: tuple[dict[str, object], ...]

    def to_payload(self) -> dict[str, object]:
        return {
            "modules": list(self.modules),
            "edges": [{"from": src, "to": dst} for src, dst in self.edges],
            "waves": [list(wave) for wave in self.waves],
            "cycles": [list(cycle) for cycle in self.cycles],
            "coupling_density": self.coupling_density,
            "review_priority": list(self.review_priority),
        }


def _module_leaf(mod: str) -> str:
    return mod.rsplit("/", 1)[-1].lower()


def _match_module_by_segments(
    target_segments: list[str],
    modules_set: set[str],
    leaf_to_mods: dict[str, list[str]],
    src_mod: str,
) -> set[str]:
    matches: set[str] = set()
    if not target_segments:
        return matches
    for i in range(len(target_segments) - 1):
        pair = f"{target_segments[i]}/{target_segments[i + 1]}"
        if pair in modules_set and pair != src_mod:
            matches.add(pair)
    if matches:
        return matches
    for seg in target_segments:
        seg_low = seg.lower()
        if seg in modules_set and seg != src_mod:
            matches.add(seg)
            continue
        cands = leaf_to_mods.get(seg_low, ())
        if len(cands) == 1 and cands[0] != src_mod:
            matches.add(cands[0])
    return matches


def _module_from_dir_parts(
    parts: list[str],
    modules_set: set[str],
    src_mod: str,
) -> str | None:
    cleaned = [p for p in parts if p and p != "."]
    if len(cleaned) >= 2:
        pair = f"{cleaned[0]}/{cleaned[1]}"
        if pair in modules_set and pair != src_mod:
            return pair
    if cleaned and cleaned[0] in modules_set and cleaned[0] != src_mod:
        return cleaned[0]
    if cleaned:
        fallback = top_level_module("/".join(cleaned))
        if fallback in modules_set and fallback != src_mod:
            return fallback
    return None


def _resolve_relative_path_module(
    rel_file: str,
    specifier: str,
    modules_set: set[str],
    src_mod: str,
) -> set[str]:
    base_dir = posixpath.dirname(rel_file.replace("\\", "/"))
    joined = posixpath.normpath(posixpath.join(base_dir, specifier))
    if joined.startswith("../") or joined == "..":
        return set()
    resolved = _module_from_dir_parts(joined.split("/"), modules_set, src_mod)
    return {resolved} if resolved else set()


def _python_import_deps(
    rel_file: str,
    text: str,
    src_mod: str,
    modules_set: set[str],
    leaf_to_mods: dict[str, list[str]],
) -> set[str]:
    deps: set[str] = set()
    try:
        tree = ast.parse(text, filename=rel_file)
    except (SyntaxError, ValueError, RecursionError):
        return deps
    rel_parts = list(Path(rel_file).parts)
    file_dir_parts = rel_parts[:-1]

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                segs = [s for s in alias.name.split(".") if s]
                deps.update(_match_module_by_segments(segs, modules_set, leaf_to_mods, src_mod))
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                ascend = node.level - 1
                if ascend <= len(file_dir_parts):
                    anchor = file_dir_parts[: len(file_dir_parts) - ascend]
                    mod_segs = [s for s in (node.module or "").split(".") if s]
                    candidate_segs = [*anchor, *mod_segs]
                    if not mod_segs and node.names:
                        for alias in node.names:
                            resolved = _module_from_dir_parts(
                                [*anchor, alias.name], modules_set, src_mod
                            )
                            if resolved:
                                deps.add(resolved)
                            else:
                                deps.update(
                                    _match_module_by_segments([alias.name], modules_set, leaf_to_mods, src_mod)
                                )
                    elif candidate_segs:
                        resolved = _module_from_dir_parts(candidate_segs, modules_set, src_mod)
                        if resolved:
                            deps.add(resolved)
                        else:
                            deps.update(
                                _match_module_by_segments(mod_segs, modules_set, leaf_to_mods, src_mod)
                            )
            elif node.module:
                segs = [s for s in node.module.split(".") if s]
                deps.update(_match_module_by_segments(segs, modules_set, leaf_to_mods, src_mod))
    return deps


def _js_import_deps(
    rel_file: str,
    text: str,
    src_mod: str,
    modules_set: set[str],
    leaf_to_mods: dict[str, list[str]],
) -> set[str]:
    deps: set[str] = set()
    for match in _JS_IMPORT_RE.finditer(text):
        spec = match.group(1).strip()
        if spec.startswith("."):
            deps.update(_resolve_relative_path_module(rel_file, spec, modules_set, src_mod))
        else:
            segs = [s for s in spec.split("/") if s and not s.startswith("@")]
            deps.update(_match_module_by_segments(segs, modules_set, leaf_to_mods, src_mod))
    return deps


def _go_import_deps(
    text: str,
    src_mod: str,
    modules_set: set[str],
    leaf_to_mods: dict[str, list[str]],
) -> set[str]:
    deps: set[str] = set()
    paths = list(_GO_IMPORT_SINGLE_RE.findall(text))
    for block in _GO_IMPORT_BLOCK_RE.findall(text):
        paths.extend(_GO_IMPORT_ENTRY_RE.findall(block))
    for raw in paths:
        segs = [s for s in raw.split("/") if s]
        deps.update(_match_module_by_segments(segs, modules_set, leaf_to_mods, src_mod))
    return deps


def _rust_import_deps(
    text: str,
    src_mod: str,
    modules_set: set[str],
    leaf_to_mods: dict[str, list[str]],
) -> set[str]:
    deps: set[str] = set()
    for ident in _RUST_USE_RE.findall(text):
        deps.update(_match_module_by_segments([ident], modules_set, leaf_to_mods, src_mod))
    for block in _RUST_USE_BRACED_RE.findall(text):
        for entry in block.split(","):
            token = entry.strip()
            if not token:
                continue
            head = token.split("::", 1)[0].split(" as ", 1)[0].strip()
            if re.fullmatch(r"[A-Za-z0-9_]+", head):
                deps.update(_match_module_by_segments([head], modules_set, leaf_to_mods, src_mod))
    for mod_name in _RUST_MOD_DECL_RE.findall(text):
        deps.update(_match_module_by_segments([mod_name], modules_set, leaf_to_mods, src_mod))
    return deps


def _path_matches_module(test_path: str, leaf: str) -> bool:
    norm = _CAMEL_SPLIT_RE.sub(r"\1_\2", test_path).lower()
    return bool(re.search(rf"(?:^|[/._-]){re.escape(leaf)}(?:$|[/._-])", norm))


def _count_exported_symbols(text: str, suffix: str) -> int:
    """Count public/exported top-level declarations (Zero-Source integer count only)."""
    if suffix == ".py":
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError, RecursionError):
            return 0
        count = 0
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if not node.name.startswith("_"):
                    count += 1
        return count
    if suffix in _JS_EXTS:
        return len(_JS_EXPORT_RE.findall(text))
    if suffix == ".rs":
        return len(_RUST_PUB_EXPORT_RE.findall(text))
    if suffix == ".go":
        return len(_GO_EXPORT_RE.findall(text))
    return 0


def _downstream_counts(modules: tuple[str, ...], edges: set[tuple[str, str]]) -> dict[str, int]:
    """Count distinct other modules that transitively depend on each module."""
    rev: dict[str, set[str]] = {m: set() for m in modules}
    for importer, dependency in edges:
        rev.setdefault(dependency, set()).add(importer)
    counts: dict[str, int] = {}
    for mod in modules:
        seen: set[str] = set()
        stack = list(rev.get(mod, ()))
        while stack:
            cur = stack.pop()
            if cur == mod or cur in seen:
                continue
            seen.add(cur)
            stack.extend(rev.get(cur, ()))
        counts[mod] = len(seen)
    return counts


def _tarjan_scc(nodes: tuple[str, ...], adj: dict[str, list[str]]) -> list[list[str]]:
    """Iterative Tarjan strongly connected components (immune to recursion limits)."""
    index_counter = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    on_stack: set[str] = set()
    tarjan_stack: list[str] = []
    sccs: list[list[str]] = []

    for start in nodes:
        if start in indices:
            continue
        indices[start] = index_counter
        lowlink[start] = index_counter
        index_counter += 1
        tarjan_stack.append(start)
        on_stack.add(start)
        call_stack: list[tuple[str, int]] = [(start, 0)]

        while call_stack:
            v, next_idx = call_stack[-1]
            neighbors = adj.get(v, [])
            if next_idx < len(neighbors):
                call_stack[-1] = (v, next_idx + 1)
                w = neighbors[next_idx]
                if w not in indices:
                    indices[w] = index_counter
                    lowlink[w] = index_counter
                    index_counter += 1
                    tarjan_stack.append(w)
                    on_stack.add(w)
                    call_stack.append((w, 0))
                elif w in on_stack:
                    if indices[w] < lowlink[v]:
                        lowlink[v] = indices[w]
            else:
                call_stack.pop()
                if call_stack:
                    parent = call_stack[-1][0]
                    if lowlink[v] < lowlink[parent]:
                        lowlink[parent] = lowlink[v]
                if lowlink[v] == indices[v]:
                    comp: list[str] = []
                    while True:
                        w = tarjan_stack.pop()
                        on_stack.remove(w)
                        comp.append(w)
                        if w == v:
                            break
                    sccs.append(sorted(comp))
    return sccs


def _compute_waves_and_cycles(
    modules: tuple[str, ...],
    edges: set[tuple[str, str]],
) -> tuple[tuple[tuple[str, ...], ...], tuple[tuple[str, ...], ...]]:
    """Compute dependency-first Kahn waves over the condensed SCC DAG.

    Edge semantics: (importer, dependency) means *dependency* is reviewed before *importer*.
    """
    if not modules:
        return (), ()
    adj: dict[str, list[str]] = {m: [] for m in modules}
    for src, dst in sorted(edges):
        adj[src].append(dst)

    sccs = _tarjan_scc(modules, adj)
    cycles = tuple(sorted(tuple(comp) for comp in sccs if len(comp) >= 2))

    # Map each module to its SCC representative (sorted first member).
    mod_to_rep: dict[str, str] = {}
    rep_members: dict[str, tuple[str, ...]] = {}
    for comp in sccs:
        rep = comp[0]
        rep_members[rep] = tuple(comp)
        for m in comp:
            mod_to_rep[m] = rep

    # Dependency-first condensed graph: dep_rep -> importer_rep.
    dependents: dict[str, set[str]] = {rep: set() for rep in rep_members}
    indegree: dict[str, int] = {rep: 0 for rep in rep_members}
    for importer, dependency in edges:
        imp_rep = mod_to_rep[importer]
        dep_rep = mod_to_rep[dependency]
        if imp_rep != dep_rep and imp_rep not in dependents[dep_rep]:
            dependents[dep_rep].add(imp_rep)
            indegree[imp_rep] += 1

    ready = sorted(rep for rep, deg in indegree.items() if deg == 0)
    waves: list[tuple[str, ...]] = []
    while ready:
        wave_mods: list[str] = []
        next_ready: list[str] = []
        for rep in ready:
            wave_mods.extend(rep_members[rep])
        waves.append(tuple(sorted(wave_mods)))
        for rep in ready:
            for nxt in sorted(dependents[rep]):
                indegree[nxt] -= 1
                if indegree[nxt] == 0:
                    next_ready.append(nxt)
        ready = sorted(next_ready)
    return tuple(waves), cycles


def _safe_read_source(root: Path, rel_path: str) -> str | None:
    try:
        candidate = root / rel_path
        if candidate.is_symlink():
            return None
        resolved = candidate.resolve()
        resolved.relative_to(root)
        if not resolved.is_file():
            return None
        if resolved.stat().st_size > MAX_FILE_BYTES:
            return None
        return resolved.read_bytes().decode("utf-8", errors="ignore")
    except (OSError, RuntimeError, ValueError):
        return None


def build_module_graph(
    bundle: GitDiffBundle,
    workspace: Path | None = None,
) -> ModuleGraph:
    """Construct a static cross-module coupling graph and review priority ordering."""
    modules = extract_modules(bundle)
    modules_set = set(modules)
    items = bundle.all_files if bundle.all_files else bundle.top_files

    leaf_to_mods: dict[str, list[str]] = {}
    for mod in modules:
        leaf_to_mods.setdefault(_module_leaf(mod), []).append(mod)

    edges: set[tuple[str, str]] = set()
    exported_by_mod: dict[str, int] = {m: 0 for m in modules}
    if workspace is not None and modules:
        try:
            root = workspace.resolve()
        except (OSError, RuntimeError):
            root = None
        if root is not None and root.is_dir():
            inspected = 0
            for item in items:
                if inspected >= MAX_INSPECTED_FILES:
                    break
                if item.role != "source":
                    continue
                src_mod = top_level_module(item.path)
                if src_mod not in modules_set:
                    continue
                suffix = Path(item.path).suffix.lower()
                if suffix not in {".py", ".go", ".rs", *_JS_EXTS}:
                    continue
                text = _safe_read_source(root, item.path)
                if text is None:
                    continue
                inspected += 1
                exported_by_mod[src_mod] = exported_by_mod.get(src_mod, 0) + _count_exported_symbols(
                    text, suffix
                )
                if len(modules) < 2:
                    continue
                if suffix == ".py":
                    deps = _python_import_deps(item.path, text, src_mod, modules_set, leaf_to_mods)
                elif suffix in _JS_EXTS:
                    deps = _js_import_deps(item.path, text, src_mod, modules_set, leaf_to_mods)
                elif suffix == ".go":
                    deps = _go_import_deps(text, src_mod, modules_set, leaf_to_mods)
                else:
                    deps = _rust_import_deps(text, src_mod, modules_set, leaf_to_mods)
                for dep in deps:
                    if dep != src_mod:
                        edges.add((src_mod, dep))

    n = len(modules)
    density = round(len(edges) / (n * (n - 1)), 4) if n >= 2 else 0.0
    waves, cycles = _compute_waves_and_cycles(modules, edges)
    cycle_members = {m for comp in cycles for m in comp}

    fan_in: dict[str, int] = {m: 0 for m in modules}
    for _importer, dependency in edges:
        fan_in[dependency] = fan_in.get(dependency, 0) + 1
    downstream = _downstream_counts(modules, edges)

    churn_by_mod: dict[str, int] = {m: 0 for m in modules}
    for item in items:
        if _is_blast_radius_item(item) or (
            modules_set == {"(root)"} and not item.is_test and item.role != "docs"
        ):
            mod = top_level_module(item.path)
            if mod in churn_by_mod:
                churn_by_mod[mod] += item.additions + item.deletions

    test_paths = [item.path for item in items if item.is_test or item.role == "test"]

    priority_rows: list[dict[str, object]] = []
    for mod in modules:
        churn = churn_by_mod.get(mod, 0)
        mod_fan_in = fan_in.get(mod, 0)
        mod_downstream = downstream.get(mod, 0)
        mod_exports = exported_by_mod.get(mod, 0)
        in_cycle = mod in cycle_members
        leaf = _module_leaf(mod)
        if bundle.test_files == 0:
            untested = True
        elif leaf and leaf != "(root)":
            untested = not any(_path_matches_module(tp, leaf) for tp in test_paths)
        else:
            untested = False
        sensitive = bool(_SENSITIVE_DOMAIN_RE.search(mod))

        reasons: list[str] = []
        score = min(40, churn // 10)
        if mod_downstream > 0:
            score += min(35, mod_downstream * 10)
            if mod_fan_in > 0:
                reasons.append(f"fan_in={mod_fan_in}")
            if mod_downstream > mod_fan_in:
                reasons.append(f"downstream={mod_downstream}")
        elif mod_fan_in > 0:
            score += min(30, mod_fan_in * 10)
            reasons.append(f"fan_in={mod_fan_in}")
        if in_cycle:
            score += 25
            reasons.append("in_cycle")
        if untested:
            score += 15
            reasons.append("no_matching_test_file")
            if mod_exports > 0:
                score += min(10, mod_exports)
                reasons.append(f"exports={mod_exports}")
        if sensitive:
            score += 15
            reasons.append("sensitive_domain")
        if churn > 0:
            reasons.append(f"churn={churn}")

        priority_rows.append({
            "module": mod,
            "risk_score": score,
            "fan_in": mod_fan_in,
            "downstream_count": mod_downstream,
            "exported_symbols_count": mod_exports,
            "churn_lines": churn,
            "untested": untested,
            "in_cycle": in_cycle,
            "reasons": reasons,
        })

    priority_rows.sort(key=lambda row: (-int(row["risk_score"]), str(row["module"])))  # type: ignore[arg-type]

    return ModuleGraph(
        modules=modules,
        edges=tuple(sorted(edges)),
        waves=waves,
        cycles=cycles,
        coupling_density=density,
        review_priority=tuple(priority_rows),
    )
