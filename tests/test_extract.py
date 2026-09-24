from ttw_core import extract


def test_extract_english_article(fixtures):
    raw = (fixtures / "article_v1.html").read_bytes()
    out = extract.extract(
        raw, url="https://example.com/story", content_type="text/html; charset=utf-8"
    )
    assert "four people familiar with the matter" in out.text
    assert "Advertisement" not in out.text
    assert "window.ads" not in out.text
    assert out.lang == "en"
    assert out.title and out.title.startswith("US military nearly boarded")


def test_extract_chinese_uses_lang_attr(fixtures):
    raw = (fixtures / "article_zh.html").read_bytes()
    out = extract.extract(raw, content_type="text/html; charset=utf-8")
    assert "人工智能" in out.text
    assert out.lang == "zh"


def test_template_churn_does_not_change_text(fixtures):
    a = extract.extract((fixtures / "article_v1.html").read_bytes(), content_type="text/html").text
    b = extract.extract(
        (fixtures / "article_v1_template_churn.html").read_bytes(), content_type="text/html"
    ).text
    assert a == b


def test_plain_text_passthrough():
    out = extract.extract(b"  hello   world \n\n\n\nbye ", content_type="text/plain")
    assert out.text == "hello world\n\nbye"
    assert out.method == "plain"


def test_decode_gb18030():
    body = '<html lang="zh"><head><meta charset="gb2312"></head><body><p>外交部发言人主持例行记者会，回答了记者提问。</p></body></html>'.encode(
        "gb18030"
    )
    out = extract.extract(body, content_type="text/html")
    assert "外交部" in out.text
