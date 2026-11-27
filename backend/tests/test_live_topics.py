import json

import httpx

from app.worker.search import SEARCH_URL, TavilySearch


def test_search_accepts_only_passages_present_in_raw_content():
    excerpt = "Direct source evidence with an identifiable publication and enough text to review."
    invented = "A summary that cannot be found anywhere in the returned source page text."

    def respond(request):
        assert str(request.url) == SEARCH_URL
        assert request.headers["Authorization"] == "Bearer test-token"
        payload = json.loads(request.content)
        assert payload["include_raw_content"] == "text"
        assert payload["include_answer"] is False
        result = {
            "url": "https://science.example.org/article#intro",
            "title": "Source article",
            "score": 0.9,
            "content": f"{excerpt} [...] {invented}",
            "raw_content": excerpt,
        }
        return httpx.Response(
            200,
            json={
                "results": [result, {**result, "url": "https://127.0.0.1/article"}],
                "answer": invented,
            },
        )

    search = TavilySearch("test-token", 1, httpx.MockTransport(respond))
    result = search.passages(["sample"])
    assert [(item["sourceUrl"], item["text"]) for item in result] == [
        ("https://science.example.org/article", excerpt),
    ]
