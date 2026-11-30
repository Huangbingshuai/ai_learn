from io import BytesIO

from docx import Document as WordDocument
from pypdf import PdfWriter

from app.services.knowledge_documents import (
    chunk_sections,
    extract_sections,
    validate_upload,
)


def test_existing_document_formats_keep_their_supported_upload_and_text_paths():
    pdf_output = BytesIO()
    pdf_writer = PdfWriter()
    pdf_writer.add_blank_page(width=72, height=72)
    pdf_writer.write(pdf_output)

    docx_output = BytesIO()
    docx = WordDocument()
    docx.add_heading("Course notes", level=1)
    docx.add_paragraph("A paragraph extracted from a Word document.")
    docx.save(docx_output)

    fixtures = [
        ("map.pdf", "application/pdf", pdf_output.getvalue(), "application/pdf"),
        (
            "notes.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            docx_output.getvalue(),
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
        ("notes.txt", "text/plain", b"A plain text passage.", "text/plain"),
        ("notes.md", "text/markdown", b"# Heading\n![Map](images/map.png)", "text/markdown"),
        ("notes.markdown", "text/plain", b"# Heading\nMarkdown alias.", "text/markdown"),
    ]

    for filename, supplied_type, payload, expected_type in fixtures:
        safe_name, resolved_type = validate_upload(filename, supplied_type, payload, 15 * 1024 * 1024)
        assert safe_name == filename
        assert resolved_type == expected_type

    docx_sections = extract_sections("notes.docx", docx_output.getvalue())
    assert "A paragraph extracted from a Word document." in docx_sections[0][1]
    txt_sections = extract_sections("notes.txt", b"A plain text passage.")
    assert txt_sections == [("正文", "A plain text passage.")]
    markdown_sections = extract_sections("notes.md", b"# Heading\n![Map](images/map.png)")
    chunks = chunk_sections(markdown_sections, chunk_chars=200, overlap_chars=0)
    assert any("![Map](images/map.png)" in chunk.content for chunk in chunks)
