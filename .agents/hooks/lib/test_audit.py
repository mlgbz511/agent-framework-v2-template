#!/usr/bin/env python3
"""Test assertion weakening soft audit (zero extra disk I/O)."""
import re

EXAMPLE_RE = re.compile(
    r"(?:^|[\\/])(?:examples?|templates?|fixtures?|node_modules|vendor|dist|build|\.git)(?:[\\/]|$)"
    r"|(?:\.example|\.sample|\.template)\.",
    re.IGNORECASE,
)

TEST_FILE_RE = re.compile(
    r"(?:\.(?:test|spec)\.[cm]?[jt]sx?$|(?:^|[\\/])test_[^\\/]+\.py$|_test\.py$|_test\.go$"
    r"|(?:^|[\\/])tests[\\/](?:[^\\/]+[\\/])*[^\\/]+\.rs$|(?:Test|Tests|Spec)\.(?:java|kt|cs|dart|swift)$"
    r"|_(?:test|spec)\.(?:rb|dart|ex|exs)$)",
    re.IGNORECASE,
)
DUNDER_TESTS_DIR_RE = re.compile(r"(?:^|[\\/])__tests__[\\/]", re.IGNORECASE)

TEST_SKIP_MARKER_RE = re.compile(
    r"(?:\b(?:it|test|describe|suite|context|specify)\s*\.\s*(?:skip|todo|fixme)\s*\("
    r"|\b(?:xit|xtest|xdescribe|xcontext|xspecify)\s*\("
    r"|@\s*pytest\.mark\.(?:skip|skipif|xfail)\b"
    r"|@\s*unittest\.skip(?:If|Unless)?\b"
    r"|\bpytest\.skip\s*\(|\bself\.skipTest\s*\("
    r"|\b[tb]\.[sS]kip(?:f|Now)?\s*\("
    r"|#\[\s*ignore\b|@(?:Disabled|Ignore)\b)",
    re.IGNORECASE,
)

TEST_ASSERTION_RE = re.compile(
    r"(?:\bassert(?:\.[A-Za-z_$][\w$]*)?\s*\(|(?:^|[;:\n])\s*assert\s+(?![=])"
    r"|\bexpect\s*\(|\bassert(?:_[a-z_]+)?!\s*\(|\bassert_[a-z_]+\s*\("
    r"|\bself\.assert[A-Z]\w*\s*\(|\b[tb]\.(?:Error|Fatal|Fail)(?:f|Now)?\s*\("
    r"|\bAssert\.[A-Z]\w*\s*\()",
    re.MULTILINE,
)

ALLOW_WEAKENING_ZH_RE = re.compile(
    r"(?:删掉?|删除|移除|去掉|清理|先?跳过|暂时跳过|禁用|注释掉?).{0,16}(?:测试|单测|用例|断言|assert|expect)",
    re.IGNORECASE,
)
ALLOW_WEAKENING_EN_RE = re.compile(
    r"\b(?:remove|delete|drop|skip|disable|ignore|comment\s+out)\s+(?:the|this|these|that|old|legacy|obsolete|flaky|failing|redundant|unit|existing\s+){0,3}(?:tests?|test\s+cases?|specs?|assertions?)\b",
    re.IGNORECASE,
)


def is_test_file_path(file_path):
    if not isinstance(file_path, str) or not file_path.strip():
        return False
    cleaned = file_path.strip().strip("'\"")
    if not cleaned or EXAMPLE_RE.search(cleaned):
        return False
    return bool(TEST_FILE_RE.search(cleaned) or DUNDER_TESTS_DIR_RE.search(cleaned))


def user_allows_test_weakening(user_text):
    if not isinstance(user_text, str) or not user_text.strip():
        return False
    return bool(ALLOW_WEAKENING_ZH_RE.search(user_text) or ALLOW_WEAKENING_EN_RE.search(user_text))


FULL_WRITE_TEST_DEF_RE = re.compile(
    r"(?:\bdef\s+test_\w+|\bit\s*\(|\btest\s*\(|\bfunc\s+Test\w+|\@Test\b|\[(?:Fact|Theory|Test)\])",
    re.MULTILINE,
)


def _extract_edit_chunks(tool_input):
    chunks = []
    if not isinstance(tool_input, dict):
        return chunks, False
    if "TargetContent" in tool_input or "ReplacementContent" in tool_input:
        chunks.append((str(tool_input.get("TargetContent") or ""), str(tool_input.get("ReplacementContent") or "")))
    if "Target" in tool_input or "Replacement" in tool_input:
        chunks.append((str(tool_input.get("Target") or ""), str(tool_input.get("Replacement") or "")))
    if "old_string" in tool_input or "new_string" in tool_input:
        chunks.append((str(tool_input.get("old_string") or ""), str(tool_input.get("new_string") or "")))
    repl_chunks = tool_input.get("ReplacementChunks")
    if isinstance(repl_chunks, list):
        for ch in repl_chunks:
            if isinstance(ch, dict):
                chunks.append((str(ch.get("TargetContent") or ""), str(ch.get("ReplacementContent") or "")))
    if not chunks:
        for key in ("CodeContent", "Content", "content", "text"):
            if isinstance(tool_input.get(key), str):
                chunks.append(("", tool_input[key]))
                return chunks, True
    return chunks, False


def audit_tool_call(tool_input, file_path, user_text="", prev_assert_count=None):
    if not is_test_file_path(file_path) or user_allows_test_weakening(user_text):
        return {"weakened": False, "reasons": [], "file": file_path}

    chunks, is_full_overwrite = _extract_edit_chunks(tool_input)
    if not chunks:
        return {"weakened": False, "reasons": [], "file": file_path}

    added_skips = 0
    old_asserts = 0
    new_asserts = 0
    for old_txt, new_txt in chunks:
        old_skips = len(TEST_SKIP_MARKER_RE.findall(old_txt))
        new_skips = len(TEST_SKIP_MARKER_RE.findall(new_txt))
        if new_skips > old_skips:
            added_skips += new_skips - old_skips
        old_asserts += len(TEST_ASSERTION_RE.findall(old_txt))
        new_asserts += len(TEST_ASSERTION_RE.findall(new_txt))

    reasons = []
    if added_skips > 0:
        reasons.append(f"新增 {added_skips} 处 skip/ignore 标记")
    if is_full_overwrite:
        full_new = chunks[0][1]
        if prev_assert_count is not None and prev_assert_count > 0 and new_asserts < prev_assert_count:
            reasons.append(f"整文件覆写导致断言数量净减少（{prev_assert_count} -> {new_asserts}）")
        elif new_asserts == 0 and FULL_WRITE_TEST_DEF_RE.search(full_new):
            reasons.append("整文件覆写测试文件后有效断言数为 0（疑似空壳 pass/覆写削弱）")
    elif old_asserts > 0 and new_asserts < old_asserts:
        reasons.append(f"断言数量净减少（{old_asserts} -> {new_asserts}）")

    return {"weakened": bool(reasons), "reasons": reasons, "file": file_path}
