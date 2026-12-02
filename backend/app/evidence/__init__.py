"""证据协议（evidence-citation/v2）：合同原文版本库、定位引用与旧协议迁移。

旧协议（excerpt-string/v1）的扫描摘录只是一串字符串，重复文本在合同中无法区分来源；
新协议的每条命中引用都携带「合同编码 + 原文版本 + 字符区间/行列 + 出现序号」，
并且可以凭引用回查同一版合同原文的具体位置。
"""
from __future__ import annotations

from .corpus import (
    Occurrence,
    TextSegment,
    TextVersion,
    CorpusLoader,
    PROTOCOL_CITATION_V2,
    PROTOCOL_LEGACY_EXCERPT_V1,
    PROTOCOL_RECEIPT_V1,
)
from .repository import EvidenceRepository
from .resolver import (
    resolve_excerpt,
    build_citation,
    citation_id_for,
    evidence_summary,
    STATUS_VERIFIED,
    STATUS_PENDING,
    STATUS_NOT_FOUND,
    STATUS_LABELS,
    REASON_DUPLICATE_MATCH,
    REASON_MISSING_SEGMENT,
    REASON_VERSION_UNAVAILABLE,
    REASON_NO_MATCH,
)
from .migration import MigrationService, LegacyPackage, MigrationPackageError, DEFAULT_LEGACY_DIR
from .service import EvidenceService

__all__ = [
    "Occurrence",
    "TextSegment",
    "TextVersion",
    "CorpusLoader",
    "PROTOCOL_CITATION_V2",
    "PROTOCOL_LEGACY_EXCERPT_V1",
    "PROTOCOL_RECEIPT_V1",
    "EvidenceRepository",
    "resolve_excerpt",
    "build_citation",
    "citation_id_for",
    "evidence_summary",
    "STATUS_VERIFIED",
    "STATUS_PENDING",
    "STATUS_NOT_FOUND",
    "STATUS_LABELS",
    "REASON_DUPLICATE_MATCH",
    "REASON_MISSING_SEGMENT",
    "REASON_VERSION_UNAVAILABLE",
    "REASON_NO_MATCH",
    "MigrationService",
    "LegacyPackage",
    "MigrationPackageError",
    "DEFAULT_LEGACY_DIR",
    "EvidenceService",
]
