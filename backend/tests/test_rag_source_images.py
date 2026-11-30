from app.worker.rag_source_images import match_rag_source_images


def _match(*, quiz, evidence, images, captions):
    return match_rag_source_images(
        quiz,
        evidence,
        document_id="doc-1",
        document_title="资料.pdf",
        image_references=set(images),
        captions=captions,
    )


def test_matches_unique_caption_only_from_cited_evidence_and_uses_each_image_once():
    result = _match(
        quiz={
            "questions": [
                {"questionId": "q1", "evidenceIds": ["e1", "e1", "e2"]},
                {"questionId": "q2", "evidenceIds": ["e2"]},
            ]
        },
        evidence=[
            {
                "evidenceId": "e1",
                "text": "图片内容描述：潮汐能发电流程。",
                "location": "第2页",
            },
            {"evidenceId": "e2", "text": "图片内容描述：太阳能电池板结构。", "location": "第3页"},
        ],
        images={"tidal.png", "solar.png"},
        captions=[
            {"sourceReference": "tidal.png", "caption": "潮汐能发电流程"},
            {"sourceReference": "solar.png", "caption": "太阳能电池板结构"},
        ],
    )

    assert result == {
        "q1": {
            "kind": "knowledge_document_image",
            "documentId": "doc-1",
            "sourceReference": "tidal.png",
            "sourceTitle": "资料.pdf",
            "location": "第2页",
        },
        "q2": {
            "kind": "knowledge_document_image",
            "documentId": "doc-1",
            "sourceReference": "solar.png",
            "sourceTitle": "资料.pdf",
            "location": "第3页",
        },
    }


def test_ambiguous_duplicate_caption_is_not_matched():
    result = _match(
        quiz={"questions": [{"questionId": "q1", "evidenceIds": ["e1"]}]},
        evidence=[{"evidenceId": "e1", "text": "图片内容描述：潮汐能发电流程。"}],
        images={"first.png", "second.png"},
        captions=[
            {"sourceReference": "first.png", "caption": "潮汐能发电流程"},
            {"sourceReference": "second.png", "caption": "潮汐能发电流程"},
        ],
    )

    assert result == {}


def test_truncated_caption_and_missing_image_are_not_matched():
    quiz = {"questions": [{"questionId": "q1", "evidenceIds": ["e1", "e2"]}]}
    evidence = [
        {"evidenceId": "e1", "text": "图片内容描述：潮汐能发电"},
        {"evidenceId": "e2", "text": "图片内容描述：已删除图片说明"},
    ]
    captions = [
        {"sourceReference": "truncated.png", "caption": "潮汐能发电流程及设备构成"},
        {"sourceReference": "missing.png", "caption": "已删除图片说明"},
    ]

    assert _match(
        quiz=quiz,
        evidence=evidence,
        images={"truncated.png"},
        captions=captions,
    ) == {}
