"""【self-evolution-bot · 2026-12-07 · 第149轮 · 模型:Xing4.1-Preview】

验证 /new 回复是纯文本单句：IM 渠道（飞书 msg_type=text）不渲染 Markdown，
**加粗/列表/代码块符号会原样贴给用户。本测试钉住 _im_new_session_reply
不再产出任何 Markdown 符号，且只一句短文本。
"""
from app.channels.manager import _im_new_session_reply

MARKDOWN_JUNK = ("**", "`", "```", "- ", "* ", "1. ")


def test_im_new_session_reply_is_plain_text_single_sentence():
    text = _im_new_session_reply("feishu", "thread-abc-123")
    assert "已切到新线程" in text
    assert "上下文重置" in text
    for junk in MARKDOWN_JUNK:
        assert junk not in text, f"Markdown 符号泄漏: {junk!r} in {text!r}"
    # 一句短文本：去掉换行后不应超过两行正文
    body = text.replace("\n", " ").strip()
    assert len(body) <= 120, f"回复过长: {len(body)} 字"


def test_im_new_session_reply_keeps_thread_id():
    text = _im_new_session_reply("feishu", "thread-abc-123")
    assert "thread-abc-123" in text
