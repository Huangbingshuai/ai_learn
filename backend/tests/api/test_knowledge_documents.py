def test_upload_uses_the_original_file_name(client, login, settings, tmp_path):
    settings.document_storage_dir = tmp_path / "private-documents"
    response = client.post(
        "/v1/knowledge-documents",
        headers=login(),
        data={"original_filename": "中国茶叶加工与风味.txt"},
        files={"file": ("temporary-8c12a.txt", "茶叶加工内容".encode(), "text/plain")},
    )

    assert response.status_code == 202, response.text
    assert response.json()["filename"] == "中国茶叶加工与风味.txt"
