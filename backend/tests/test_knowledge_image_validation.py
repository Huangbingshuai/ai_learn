from app.services import knowledge_documents as documents

PNG = b"\x89PNG\r\n\x1a\ndata"


def test_image_references_are_normalized_and_unsafe_or_remote_paths_are_rejected():
    assert documents.normalize_image_reference("./images/map%20one.png") == "images/map one.png"
    assert documents.normalize_image_reference("images/map.png?v=2#preview") == "images/map.png"
    for reference in (
        "../outside.png",
        "images/%2e%2e/outside.png",
        "/absolute/image.png",
        "C:\\image.png",
        "https://example.com/image.png",
        "//example.com/image.png",
    ):
        assert documents.normalize_image_reference(reference) is None


def test_image_batch_rejects_bad_images_without_dropping_valid_siblings():
    accepted, rejected = documents.validate_image_batch(
        [
            documents.ImageInput("map.png", "image/png", PNG),
            documents.ImageInput("not-really.jpg", "image/jpeg", PNG),
            documents.ImageInput("flow.webp", "image/webp", b"RIFFxxxxWEBPdata"),
        ]
    )

    assert [image.filename for image in accepted] == ["map.png", "flow.webp"]
    assert [(filename, error.code) for filename, error in rejected] == [
        ("not-really.jpg", "INVALID_IMAGE")
    ]


def test_image_count_and_aggregate_limits_are_applied_per_file(monkeypatch):
    monkeypatch.setattr(documents, "MAX_DOCUMENT_IMAGE_FILES", 3)
    monkeypatch.setattr(documents, "MAX_DOCUMENT_IMAGE_TOTAL_BYTES", len(PNG) * 2)
    inputs = [
        documents.ImageInput("first.png", "image/png", PNG),
        documents.ImageInput("second.png", "image/png", PNG),
        documents.ImageInput("third.png", "image/png", PNG),
        documents.ImageInput("fourth.png", "image/png", PNG),
    ]

    accepted, rejected = documents.validate_image_batch(inputs)

    assert [image.filename for image in accepted] == ["first.png", "second.png"]
    assert [(filename, error.code) for filename, error in rejected] == [
        ("third.png", "IMAGE_BATCH_TOO_LARGE"),
        ("fourth.png", "TOO_MANY_IMAGES"),
    ]
