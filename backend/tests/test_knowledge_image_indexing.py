from app.services.knowledge_image_indexing import (
    enrich_sections_with_image_captions,
    find_image_occurrences,
)


def test_find_image_occurrences_uses_normalized_exact_reference_and_local_context():
    sections = [
        (
            "湿地分布",
            "河流汇入湿地。![分布图](./images/wetland.png?view=1)湿地在下游扩展。",
        ),
        ("水循环", "![同一张图](images/wetland.png)另一处文字。"),
    ]

    occurrences = find_image_occurrences(sections, "images/wetland.png", 100)

    assert len(occurrences) == 2
    assert [item.location for item in occurrences] == ["湿地分布", "水循环"]
    assert all(item.source_reference == "images/wetland.png" for item in occurrences)
    assert "河流汇入湿地" in occurrences[0].context
    assert "分布图" in occurrences[0].context
    assert "![" not in occurrences[0].context
    assert len(occurrences[0].context) <= 100


def test_missing_ambiguous_or_remote_references_are_not_attached():
    sections = [("正文", "有一张 ![地图](images/map.png) 和一张 ![图表](images/other.png)。")]

    assert find_image_occurrences(sections, "images/missing.png", 300) == []
    assert find_image_occurrences(sections, "https://example.com/map.png", 300) == []


def test_enrich_sections_inserts_caption_at_every_exact_occurrence_and_keeps_location():
    sections = [
        ("第 2 页", "湿地分布如下：![湿地地图](images/map.png)；下游河口形成潮滩。"),
        ("第 3 页", "复用图片：![湿地地图](./images/map.png)。"),
    ]

    enriched = enrich_sections_with_image_captions(
        sections,
        {"images/map.png": "地图显示湿地沿河口两侧分布。", "images/orphan.png": "不得附加"},
    )

    assert [location for location, _ in enriched] == ["第 2 页", "第 3 页"]
    assert all("地图显示湿地沿河口两侧分布" in text for _, text in enriched)
    assert all("不得附加" not in text for _, text in enriched)
    assert all("images/map.png" not in text for _, text in enriched)


def test_enrich_sections_with_no_captions_preserves_alt_text_without_fake_description():
    sections = [("正文", "前文。![流程图](images/broken.png)后文。")]

    enriched = enrich_sections_with_image_captions(sections, {})

    assert enriched == sections
    degraded = enrich_sections_with_image_captions(sections, {"images/another.png": "不匹配"})
    assert "图片：流程图" in degraded[0][1]
    assert "不匹配" not in degraded[0][1]
