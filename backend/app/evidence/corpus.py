"""合同原文版本库：分段装载、按版本组装全文、把任意摘录解析为带坐标的出现位置。

定位坐标同时给出：

- ``start/end``：在该版本组装全文中的 Unicode 字符区间（半开区间）；
- ``line/column``：1 基行号与列号（行按 ``\\n`` 切分）；
- ``occurrence_index/occurrence_count``：同一摘录在本版中的第几次出现/总出现次数，
  这样完全重复的原句也能被区分并分别送审；
- ``segment_id/segment_title``：命中所在的原文段，便于回查迁移包中的段文件。

语料不完整（清单声明的段文件缺失）时 :attr:`TextVersion.complete` 为 False，
调用方不得把「在可用文本中唯一命中」当成已核验位置。
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
from typing import Any

PROTOCOL_CITATION_V2 = "evidence-citation/v2"
PROTOCOL_LEGACY_EXCERPT_V1 = "excerpt-string/v1"
PROTOCOL_RECEIPT_V1 = "adoption-receipt/v1"


@dataclass(frozen=True)
class Occurrence:
    """摘录在某一版合同原文中的一次具体出现。"""

    index: int
    occurrence_count: int
    start: int
    end: int
    line: int
    column: int
    end_line: int
    segment_id: str
    segment_title: str
    provisional: bool = False  # 语料不完整时的可见命中，只能作为候选

    def locator(self) -> dict[str, Any]:
        return {
            "kind": "char-range",
            "start": self.start,
            "end": self.end,
            "line": self.line,
            "column": self.column,
            "end_line": self.end_line,
            "occurrence_index": self.index,
            "occurrence_count": self.occurrence_count,
            "segment_id": self.segment_id,
            "segment_title": self.segment_title,
            "provisional": self.provisional,
        }


@dataclass
class TextSegment:
    order: int
    segment_id: str
    title: str
    file: str
    text: str
    sha256: str
    available: bool
    declared_lines: list[int] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "order": self.order,
            "segment_id": self.segment_id,
            "title": self.title,
            "file": self.file,
            "sha256": self.sha256,
            "available": self.available,
            "declared_lines": self.declared_lines,
            "chars": len(self.text),
        }


@dataclass
class TextVersion:
    version_id: str
    contract_code: str
    contract_name: str
    label: str
    protocol: str
    segments: list[TextSegment]
    full_text: str
    source_dir: str = ""
    missing_segments: list[dict[str, Any]] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return not self.missing_segments

    @property
    def content_sha256(self) -> str:
        return hashlib.sha256(self.full_text.encode("utf-8")).hexdigest()

    def line_count(self) -> int:
        return len(self.full_text.split("\n"))

    def line_text(self, line_no: int) -> str:
        lines = self.full_text.split("\n")
        if 1 <= line_no <= len(lines):
            return lines[line_no - 1]
        return ""

    def _offset_to_line_col(self, offset: int) -> tuple[int, int]:
        line_starts = _build_line_starts(self.full_text)
        line_no = 1
        for idx, start in enumerate(line_starts):
            if start <= offset:
                line_no = idx + 1
            else:
                break
        return line_no, offset - line_starts[line_no - 1] + 1

    def _segment_at(self, offset: int) -> TextSegment:
        """按实际组装结果把偏移映射回所在段（缺失段不参与组装）。"""
        ordered = sorted((s for s in self.segments if s.available), key=lambda s: s.order)
        if not ordered:
            return self.segments[-1]
        cursor = 0
        for idx, seg in enumerate(ordered):
            seg_start = cursor
            seg_end = cursor + len(seg.text)
            if seg_start <= offset < seg_end:
                return seg
            if idx == len(ordered) - 1 and offset >= seg_start:
                return seg
            cursor = seg_end + 1  # 段间拼接的 "\n"
        return ordered[-1]

    def occurrences(self, quote: str) -> list[Occurrence]:
        """返回 quote 在本版全文中的全部出现，按位置排序。"""
        if not quote:
            return []
        positions: list[int] = []
        search_from = 0
        while True:
            pos = self.full_text.find(quote, search_from)
            if pos < 0:
                break
            positions.append(pos)
            search_from = pos + 1
        count = len(positions)
        results: list[Occurrence] = []
        for index, start in enumerate(positions, start=1):
            end = start + len(quote)
            line, column = self._offset_to_line_col(start)
            end_line, _ = self._offset_to_line_col(max(start, end - 1))
            seg = self._segment_at(start)
            results.append(
                Occurrence(
                    index=index,
                    occurrence_count=count,
                    start=start,
                    end=end,
                    line=line,
                    column=column,
                    end_line=end_line,
                    segment_id=seg.segment_id if seg.available else seg.segment_id,
                    segment_title=seg.title,
                    provisional=not self.complete,
                )
            )
        return results

    def source_window(
        self,
        *,
        line: int | None = None,
        start: int | None = None,
        end: int | None = None,
        quote: str | None = None,
        context_lines: int = 2,
    ) -> dict[str, Any]:
        """回查同一版原文：按行或字符区间取窗口；给 quote 时定位其全部出现并高亮。"""
        lines = self.full_text.split("\n")
        matches = [
            {"line": o.line, "column": o.column, "start": o.start, "end": o.end,
             "occurrence_index": o.index, "occurrence_count": o.occurrence_count}
            for o in self.occurrences(quote)
        ] if quote else []

        window_lines: dict[str, Any] = {}
        if line is not None:
            lo = max(1, line - context_lines)
            hi = min(len(lines), line + context_lines)
            window_lines = {"from_line": lo, "to_line": hi,
                            "lines": [{"line": i, "text": lines[i - 1]} for i in range(lo, hi + 1)]}
        elif start is not None and end is not None:
            s = max(0, start)
            e = min(len(self.full_text), end)
            window_lines = {"start": s, "end": e, "text": self.full_text[s:e]}
        elif quote and matches:
            first = matches[0]
            ln = first["line"]
            lo = max(1, ln - context_lines)
            hi = min(len(lines), ln + context_lines)
            window_lines = {"from_line": lo, "to_line": hi,
                            "lines": [{"line": i, "text": lines[i - 1]} for i in range(lo, hi + 1)]}
        return {
            "version_id": self.version_id,
            "contract_code": self.contract_code,
            "label": self.label,
            "complete": self.complete,
            "missing_segments": self.missing_segments,
            "line_count": len(lines),
            "content_sha256": self.content_sha256,
            "matches": matches,
            "window": window_lines,
        }

    def to_meta(self) -> dict[str, Any]:
        return {
            "version_id": self.version_id,
            "contract_code": self.contract_code,
            "contract_name": self.contract_name,
            "label": self.label,
            "protocol": self.protocol,
            "complete": self.complete,
            "line_count": self.line_count(),
            "char_count": len(self.full_text),
            "content_sha256": self.content_sha256,
            "missing_segments": self.missing_segments,
            "segments": [s.to_dict() for s in sorted(self.segments, key=lambda x: x.order)],
        }


def _build_line_starts(text: str) -> list[int]:
    starts = [0]
    for i, ch in enumerate(text):
        if ch == "\n":
            starts.append(i + 1)
    return starts


class CorpusLoader:
    """从迁移包目录装载合同原文版本。

    目录约定：``<root>/<contract_code>/<version_id>/manifest.json``，
    段文件路径相对版本目录。``overlay_dirs`` 用于修复件覆盖（按段文件名匹配）。
    """

    @staticmethod
    def load_version_dir(version_dir: str | Path, overlay_dirs: list[str | Path] | None = None) -> TextVersion:
        vdir = Path(version_dir)
        manifest_path = vdir / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        overlays: dict[str, Path] = {}
        for overlay in overlay_dirs or []:
            odir = Path(overlay)
            if not odir.is_dir():
                continue
            for p in odir.iterdir():
                if p.is_file() and p.suffix == ".txt":
                    overlays[p.name] = p

        segments: list[TextSegment] = []
        missing: list[dict[str, Any]] = []
        parts: list[str] = []
        for item in sorted(manifest["segments"], key=lambda x: x["order"]):
            rel = item["file"]
            seg_path = vdir / rel
            overlay_path = overlays.get(Path(rel).name)
            used_overlay = False
            if not seg_path.exists() and overlay_path is not None:
                seg_path = overlay_path
                used_overlay = True
            if seg_path.exists():
                raw = seg_path.read_text(encoding="utf-8")
                digest = hashlib.sha256(seg_path.read_bytes()).hexdigest()
                segments.append(TextSegment(
                    order=item["order"],
                    segment_id=item["segment_id"],
                    title=item.get("title", item["segment_id"]),
                    file=rel,
                    text=raw,
                    sha256=digest,
                    available=True,
                    declared_lines=item.get("declared_lines", []),
                ))
                parts.append(raw)
                if used_overlay:
                    missing.append({
                        "segment_id": item["segment_id"],
                        "title": item.get("title", item["segment_id"]),
                        "file": rel,
                        "recovered_from_overlay": str(overlay_path),
                    })
                    # 覆盖补回后不再算缺失：从 missing 中移除占位（下面统一重建）
                    missing = [m for m in missing if m["segment_id"] != item["segment_id"]]
            else:
                segments.append(TextSegment(
                    order=item["order"],
                    segment_id=item["segment_id"],
                    title=item.get("title", item["segment_id"]),
                    file=rel,
                    text="",
                    sha256="",
                    available=False,
                    declared_lines=item.get("declared_lines", []),
                ))
                missing.append({
                    "segment_id": item["segment_id"],
                    "title": item.get("title", item["segment_id"]),
                    "file": rel,
                    "declared_lines": item.get("declared_lines", []),
                    "reason": "迁移包中该段原文文件缺失",
                })

        full_text = "\n".join(parts)
        return TextVersion(
            version_id=manifest["version_id"],
            contract_code=manifest.get("contract_code", vdir.parent.name),
            contract_name=manifest.get("contract_name", ""),
            label=manifest.get("label", manifest["version_id"]),
            protocol=manifest.get("protocol", "contract-text/segment-manifest-v1"),
            segments=segments,
            full_text=full_text,
            source_dir=str(vdir),
            missing_segments=missing,
        )

    @staticmethod
    def load_tree(root: str | Path, overlay_dirs: list[str | Path] | None = None) -> list[TextVersion]:
        root_path = Path(root)
        versions: list[TextVersion] = []
        if not root_path.is_dir():
            return versions
        for contract_dir in sorted(p for p in root_path.iterdir() if p.is_dir()):
            for version_dir in sorted(p for p in contract_dir.iterdir() if p.is_dir()):
                if (version_dir / "manifest.json").exists():
                    versions.append(CorpusLoader.load_version_dir(version_dir, overlay_dirs))
        return versions
