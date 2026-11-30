from io import BytesIO
from zipfile import ZipFile

from app.services.mineru import _markdown_from_archive

PNG = b"\x89PNG\r\n\x1a\ndata"


def _archive(files: dict[str, bytes]) -> bytes:
    output = BytesIO()
    with ZipFile(output, "w") as package:
        for filename, payload in files.items():
            package.writestr(filename, payload)
    return output.getvalue()


def test_mineru_retains_only_valid_referenced_images_in_markdown_order():
    markdown = (
        "# 地理知识\n先观察地图。\n\n"
        "![湿地分布](images/wetland.png)\n"
        "![水循环](images/water.webp)\n"
        "![缺失图片](images/missing.png)\n"
        "![损坏图片](images/broken.png)\n"
        "![未引用](../outside.png)"
    )
    extraction = _markdown_from_archive(
        _archive(
            {
                "full.md": markdown.encode(),
                "images/wetland.png": PNG,
                "images/water.webp": b"RIFFxxxxWEBPdata",
                "images/broken.png": b"not a PNG",
                "images/unreferenced.png": PNG,
                "../outside.png": PNG,
            }
        ),
        max_chars=1000,
    )

    assert extraction.sections[0][0] == "地理知识"
    assert "先观察地图" in extraction.sections[0][1]
    assert [image.source_reference for image in extraction.images] == [
        "images/wetland.png",
        "images/water.webp",
    ]
    assert [image.media_type for image in extraction.images] == ["image/png", "image/webp"]


def test_mineru_images_relative_to_selected_markdown_folder_are_found():
    markdown = "正文内容。\n\n![示意图](images/flow.gif)"
    extraction = _markdown_from_archive(
        _archive(
            {
                "auto/full.md": markdown.encode(),
                "auto/images/flow.gif": b"GIF89aimage-data",
                "images/flow.gif": PNG,
            }
        ),
        max_chars=1000,
    )

    assert len(extraction.images) == 1
    assert extraction.images[0].source_reference == "images/flow.gif"
    assert extraction.images[0].media_type == "image/gif"


def test_empty_and_oversized_images_are_ignored_without_losing_valid_siblings():
    extraction = _markdown_from_archive(
        _archive(
            {
                "full.md": (
                    "![空图](images/empty.png) ![超大图](images/large.png) "
                    "![可用图](images/valid.png)"
                ).encode(),
                "images/empty.png": b"",
                "images/large.png": PNG + (b"x" * (10 * 1024 * 1024)),
                "images/valid.png": PNG,
            }
        ),
        max_chars=1000,
    )

    assert [image.source_reference for image in extraction.images] == ["images/valid.png"]
