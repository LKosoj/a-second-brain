"""Tests for attachment-image markdown helpers in telegram_markup.py."""

from d_brain.services.telegram_markup import (
    extract_attachment_image_refs,
    html_to_markdown_v2,
    markdown_to_document_html,
    markdown_to_html,
    markdown_to_markdown_v2,
    replace_markdown_image_links,
)


def test_extract_attachment_image_refs_finds_image_syntax_only() -> None:
    markdown = (
        "See ![chart](attachments/charts/2026-09-25-x.png) "
        "and [a link](attachments/charts/2026-09-25-x.png)."
    )

    assert extract_attachment_image_refs(markdown) == [
        "attachments/charts/2026-09-25-x.png"
    ]


def test_extract_attachment_image_refs_is_case_insensitive_on_extension() -> None:
    markdown = "![chart](attachments/charts/x.PNG)"

    assert extract_attachment_image_refs(markdown) == ["attachments/charts/x.PNG"]


def test_extract_attachment_image_refs_ignores_non_attachment_paths() -> None:
    markdown = "![a](thoughts/photo.png)"

    assert extract_attachment_image_refs(markdown) == []


def test_extract_attachment_image_refs_ignores_https_links() -> None:
    markdown = "![a](https://example.com/attachments/photo.png)"

    assert extract_attachment_image_refs(markdown) == []


def test_extract_attachment_image_refs_ignores_data_uri() -> None:
    markdown = "![a](data:image/png;base64,AAA)"

    assert extract_attachment_image_refs(markdown) == []


def test_extract_attachment_image_refs_ignores_traversal_and_absolute() -> None:
    markdown = (
        "![a](attachments/../secret.png) "
        "![b](/etc/passwd.png) "
        "![c](../attachments/photo.png) "
        "![d](attachments//x.png)"
    )

    assert extract_attachment_image_refs(markdown) == []


def test_extract_attachment_image_refs_ignores_disallowed_extension() -> None:
    markdown = "![a](attachments/evil.svg)"

    assert extract_attachment_image_refs(markdown) == []


def test_extract_attachment_image_refs_strips_title_variants() -> None:
    markdown = (
        '![a](attachments/x.png "Title") '
        "![b](attachments/y.png 'Title') "
        "![c](attachments/z.png (Title))"
    )

    assert extract_attachment_image_refs(markdown) == [
        "attachments/x.png",
        "attachments/y.png",
        "attachments/z.png",
    ]


def test_extract_attachment_image_refs_strips_angle_brackets() -> None:
    markdown = (
        "![a](<attachments/x.png>) "
        '![b](<attachments/y.png> "Title")'
    )

    assert extract_attachment_image_refs(markdown) == [
        "attachments/x.png",
        "attachments/y.png",
    ]


def test_extract_attachment_image_refs_titles_do_not_bypass_validation() -> None:
    markdown = (
        '![a](attachments/../secret.png "Title") '
        '![b](/etc/passwd.png "Title") '
        '![c](attachments/evil.svg "Title") '
        '![d](https://example.com/x.png "Title")'
    )

    assert extract_attachment_image_refs(markdown) == []


def test_replace_markdown_image_links_substitutes_resolved_value() -> None:
    markdown = "before ![chart](attachments/x.png) after"

    result = replace_markdown_image_links(markdown, lambda href: f"data:{href}")

    assert result == "before ![chart](data:attachments/x.png) after"


def test_replace_markdown_image_links_falls_back_to_alt_text_when_unresolved() -> None:
    markdown = "before ![chart](attachments/x.png) after"

    result = replace_markdown_image_links(markdown, lambda href: None)

    assert result == "before chart after"


def test_replace_markdown_image_links_resolves_title_and_angle_bracket_hrefs() -> None:
    markdown = (
        'a ![x](attachments/x.png "Title") '
        "b ![y](<attachments/y.png>)"
    )

    result = replace_markdown_image_links(markdown, lambda path: f"data:{path}")

    assert result == (
        "a ![x](data:attachments/x.png) b ![y](data:attachments/y.png)"
    )


def test_replace_markdown_image_links_leaves_non_attachment_content_unchanged() -> None:
    markdown = (
        "[link](https://example.com) and ![b](thoughts/photo.png) "
        "and ![c](attachments/x.png)"
    )

    result = replace_markdown_image_links(markdown, lambda href: None)

    assert result == (
        "[link](https://example.com) and ![b](thoughts/photo.png) and c"
    )


# --- regression tests for audit fixes (formerly test_fix_markup) ---
# Regression tests: emphasis regexes must not corrupt code spans.
#
# Audit finding: `markdown_to_html` applied the bold/italic regexes after
# `<code>` spans were already produced, so `*` characters inside inline code
# (e.g. `` `*.md` ``) were misread as emphasis markers. This also made a lone
# `*` used as a multiplication operator (`5 * 3 * 2`) turn italic, and made
# `markdown_to_markdown_v2` emit unbalanced backticks/underscores that Telegram
# rejects outright.


def test_code_span_with_asterisks_is_not_split_into_italic() -> None:
    html = markdown_to_html("Файлы `*.md` и `*.txt`")

    assert html == "Файлы <code>*.md</code> и <code>*.txt</code>"


def test_bold_markers_inside_code_span_stay_literal() -> None:
    html = markdown_to_html("code `**bold**`")

    assert html == "code <code>**bold**</code>"


def test_lone_asterisk_operator_does_not_open_italic() -> None:
    html = markdown_to_html("5 * 3 * 2 = 30")

    assert html == "5 * 3 * 2 = 30"
    assert "<i>" not in html


def test_markdown_to_markdown_v2_balances_backticks_for_code_with_asterisks() -> None:
    v2 = markdown_to_markdown_v2("Файлы `*.md` и `*.txt`")

    assert v2.count("`") % 2 == 0
    assert v2 == "Файлы `*.md` и `*.txt`"


def test_markdown_to_markdown_v2_heading_with_nested_bold() -> None:
    assert markdown_to_markdown_v2("# **Заголовок**") == "*Заголовок*"
    assert markdown_to_markdown_v2("## **Hello** world") == "*Hello world*"
    assert markdown_to_markdown_v2("# **Hello** *world*") == "*Hello _world_*"
    assert "**" not in markdown_to_markdown_v2("# **Заголовок**")


def test_html_to_markdown_v2_nested_strong_and_bold() -> None:
    assert html_to_markdown_v2("<b><strong>Hello</strong> world</b>") == "*Hello world*"


def test_markdown_to_document_html_sanitizes_unsafe_href_schemes() -> None:
    markdown = (
        "[xss1](javascript:alert(1)) "
        "[xss2](JaVaScRiPt:alert(2)) "
        "[xss3](vbscript:msgbox(1)) "
        "[xss4](data:text/html,<script>alert(1)</script>) "
        "[ok1](https://example.com/a?x=1) "
        "[ok2](http://example.com) "
        "[ok3](mailto:user@example.com) "
        "[ok4](#section-1) "
        "[ok5](/docs/page)"
    )

    rendered = markdown_to_document_html(markdown)

    assert "javascript:" not in rendered.lower()
    assert "vbscript:" not in rendered.lower()
    assert "data:text/html" not in rendered.lower()
    assert rendered.count('href="#"') == 4
    assert 'href="https://example.com/a?x=1"' in rendered
    assert 'href="http://example.com"' in rendered
    assert 'href="mailto:user@example.com"' in rendered
    assert 'href="#section-1"' in rendered
    assert 'href="/docs/page"' in rendered


def test_images_after_checkbox_and_wikilink() -> None:
    markdown = ('- [ ] task ![first](attachments/a.png) '
                '[[note]] ![second](attachments/b(1).jpg)')
    assert extract_attachment_image_refs(markdown) == [
        'attachments/a.png', 'attachments/b(1).jpg'
    ]
    assert replace_markdown_image_links(markdown, lambda path: 'resolved/' + path) == (
        '- [ ] task ![first](resolved/attachments/a.png) '
        '[[note]] ![second](resolved/attachments/b(1).jpg)'
    )


def test_nested_brackets_in_link_labels() -> None:
    markdown = '[Текст [1]](url) ![Фото [1]](attachments/a.jpg)'
    assert extract_attachment_image_refs(markdown) == ['attachments/a.jpg']
    assert replace_markdown_image_links(markdown, lambda path: 'resolved/' + path) == (
        '[Текст [1]](url) ![Фото [1]](resolved/attachments/a.jpg)'
    )
