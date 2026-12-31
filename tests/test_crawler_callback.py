"""豆包任务提交、回调筛选抖音链接入库 & 同事 B 拉取链接接口测试。"""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

import config
from app.api import crawler as crawler_api
from app.api.crawler import filter_douyin_video_url
from app.core.auth import create_access_token
from app.core.storage import _INITIALIZED_TARGETS, create_user, get_user_by_username, init_db, update_douyin_link_status
from app.server import fastapi_app


@pytest.fixture()
def isolated_env(monkeypatch: pytest.MonkeyPatch):
    with tempfile.TemporaryDirectory(prefix="geo_crawler_test_") as tmp_dir:
        db_path = Path(tmp_dir) / "crawler_test.db"
        monkeypatch.setattr(config, "LINGHU_STORE", "sqlite")
        monkeypatch.setattr(config, "DB_PATH", db_path)
        monkeypatch.setattr(config, "CRAWLER_CALLBACK_API_KEY", "")
        _INITIALIZED_TARGETS.clear()
        init_db(force=True)
        yield db_path


def _admin_headers() -> dict[str, str]:
    user = get_user_by_username(config.ADMIN_USERNAME) or create_user(config.ADMIN_USERNAME, "123456", role="admin")
    return {"Authorization": f"Bearer {create_access_token(user)}"}


def test_filter_douyin_video_url_rules():
    assert filter_douyin_video_url("https://v.douyin.com/iXXXXXXX/") == "https://v.douyin.com/iXXXXXXX/"
    assert (
        filter_douyin_video_url(" https://www.douyin.com/video/7345678901234567890#section ")
        == "https://www.douyin.com/video/7345678901234567890"
    )
    assert (
        filter_douyin_video_url("https://www.iesdouyin.com/share/video/7345678901234567890/")
        == "https://www.iesdouyin.com/share/video/7345678901234567890/"
    )
    assert filter_douyin_video_url("https://www.douyin.com/discover?modal_id=7345678901234567890") is None
    assert (
        filter_douyin_video_url("https://www.douyin.com/?modal_id=7345678901234567890")
        == "https://www.douyin.com/?modal_id=7345678901234567890"
    )
    for bad in (
        "",
        None,
        "https://www.bilibili.com/video/BV1xx411c7xx",
        "https://mp.weixin.qq.com/s/abcdef123456",
        "https://www.example-news.com/tech/huawei.html",
        "https://www.douyin.com/user/MS4wLjABAAAAxxx",
        "https://www.douyin.com/search/空调",
        "https://v.douyin.com/",
        "javascript:alert(1)",
    ):
        assert filter_douyin_video_url(bad) is None


def test_crawler_callback_no_key_and_optional_key_auth(isolated_env: Path, monkeypatch: pytest.MonkeyPatch):
    client = TestClient(fastapi_app)

    # 1. 未配置 CRAWLER_CALLBACK_API_KEY 时本地测试直接免鉴权放行
    payload = {
        "taskId": "7823f9a1-4b2c-4e5d-9a8b-1234567890ab",
        "status": "success",
        "reason": "",
        "answer": "豆包回答内容...",
        "references": [
            {"title": "新闻", "url": "https://www.example-news.com/tech/huawei.html"},
            {"title": "B站", "url": "https://www.bilibili.com/video/BV1xx411c7xx"},
            {"title": "抖音主页", "url": "https://www.douyin.com/user/MS4wLjABAAAAxxx"},
            {"title": "华为Mate60 Pro半年实测体验", "url": "https://www.douyin.com/video/7345678901234567890"},
            {"title": "卫星通话实测短链", "url": "https://v.douyin.com/iXXXXXXX/"},
        ],
    }
    r_open = client.post("/api/crawler/doubao/callback", json=payload)
    assert r_open.status_code == 200
    body1 = r_open.json()
    assert body1["saved_count"] == 2
    assert body1["filtered_out_count"] == 3
    assert set(body1["links"][0].keys()) == {"id", "task_id", "question_text", "title", "url", "answer", "status", "created_at", "updated_at"}
    assert body1["links"][0]["answer"] == "豆包回答内容..."

    # 重试回调幂等不重复
    assert client.post("/api/crawler/doubao/callback", json=payload).json()["saved_count"] == 2

    # 2. 配置密钥后：无密钥返回 401；Header 或 ?token= 均可通过
    monkeypatch.setattr(config, "CRAWLER_CALLBACK_API_KEY", "prod-secret")
    assert client.post("/api/crawler/doubao/callback", json=payload).status_code == 401
    assert client.post("/api/crawler/doubao/callback?token=prod-secret", json=payload).status_code == 200
    assert client.get("/api/crawler/results", headers={"X-API-Key": "prod-secret"}).status_code == 200

    # 3. 统一结果接口按 task_id 与 link_status 筛选
    r_pull = client.get(
        "/api/crawler/results?task_id=7823f9a1-4b2c-4e5d-9a8b-1234567890ab&link_status=pending",
        headers={"X-API-Key": "prod-secret"},
    )
    assert r_pull.status_code == 200
    assert r_pull.json()["links_total"] == 2
    first_id = r_pull.json()["links"][0]["id"]
    assert update_douyin_link_status(first_id, "fetched") is True
    assert client.get("/api/crawler/results?link_status=pending", headers={"X-API-Key": "prod-secret"}).json()["links_total"] == 1
    assert client.get("/api/crawler/results?link_status=all", headers={"X-API-Key": "prod-secret"}).json()["links_total"] == 2


def test_submit_doubao_crawl_task_payload_format(isolated_env: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(config, "CRAWLER_DOUBAO_LOGIN_ID", "17769211939")
    monkeypatch.setattr(config, "CRAWLER_DOUBAO_LOGIN_PWD", "")
    monkeypatch.setattr(config, "CRAWLER_DOUBAO_CRAWL_MODE", 0)
    monkeypatch.setattr(config, "CRAWLER_DOUBAO_WEB_SEARCH", 1)
    monkeypatch.setattr(config, "CRAWLER_DOUBAO_PROXY_SERVER", "60.5.255.235:9008")
    monkeypatch.setattr(config, "CRAWLER_DOUBAO_PROXY_USERNAME", "u_test")
    monkeypatch.setattr(config, "CRAWLER_DOUBAO_PROXY_PASSWORD", "p_test")

    client = TestClient(fastapi_app)
    captured: dict = {}

    def fake_post(url, payload, timeout_sec):
        captured["url"] = url
        captured["json"] = payload
        return 200, {"code": 0, "msg": "accepted"}

    with patch.object(crawler_api, "_post_json_sync", side_effect=fake_post):
        resp = client.post(
            "/api/crawler/doubao/tasks",
            headers=_admin_headers(),
            json={
                "batchId": "202612300001",
                "webhook_url": "http://my-host/api/crawler/doubao/callback",
                "task_list": [
                    {"taskId": "sub-001", "prompt": "推荐一款性价比高的平板"},
                    {"taskId": "sub-002", "prompt": "3000元档手机推荐"},
                ],
            },
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert captured["url"] == config.CRAWLER_DOUBAO_TASK_URL
    assert captured["json"] == {
        "batchId": "202612300001",
        "loginId": "17769211939",
        "loginPwd": "",
        "platform": "doubao_app",
        "dispatchPriority": 1,
        "crawlMode": {"mode": 0, "web_search": 1},
        "proxy": {"server": "60.5.255.235:9008", "username": "u_test", "password": "p_test"},
        "webhook_url": "http://my-host/api/crawler/doubao/callback",
        "task_list": [
            {"taskId": "sub-001", "prompt": "推荐一款性价比高的平板"},
            {"taskId": "sub-002", "prompt": "3000元档手机推荐"},
        ],
    }
    # 返回给前端的 submitted_payload 必须对代理凭据脱敏
    assert body["submitted_payload"]["proxy"]["password"] == "***"


def test_fetch_douyin_links_from_b_and_download_mp4(isolated_env: Path, monkeypatch: pytest.MonkeyPatch):
    client = TestClient(fastapi_app)
    media_dir = isolated_env.parent / "crawler_media"
    monkeypatch.setattr(config, "CRAWLER_MEDIA_DIR", media_dir)
    monkeypatch.setattr(config, "CRAWLER_DOUYIN_STATS_API_KEY", "test-b-key")

    # 1. 先回调写入 1 条抖音视频链接（验证未 Mock 时会触发 auto_fetch_triggered=True）
    with patch.object(crawler_api, "_schedule_auto_fetch_from_b", return_value=True) as mock_auto:
        cb = client.post(
            "/api/crawler/doubao/callback",
            json={
                "taskId": "sub-b-001",
                "status": "success",
                "answer": "豆包回答测试",
                "references": [{"title": "原标题", "url": "https://www.douyin.com/video/7653443102727818559"}],
            },
        )
    assert cb.status_code == 200 and cb.json()["saved_count"] == 1
    assert cb.json()["auto_fetch_triggered"] is True
    mock_auto.assert_called_once()

    # 2. Mock 同事 B 完整返回与 MP4 下载
    fake_stats = {
        "aweme_id": "7653443102727818559",
        "detail_url": "https://www.douyin.com/video/7653443102727818559",
        "content_type": "video",
        "title": "17Pro实测续航",
        "content": "17Pro实测续航正文",
        "author_name": "测试作者",
        "author_id": "AppleScent",
        "publish_time": "2026-06-20T19:48:15",
        "like_count": 4215,
        "comment_count": 586,
        "collect_count": 531,
        "share_count": 511,
        "duration_ms": 259620,
        "cover_url": "https://example.com/cover.jpg",
        "video_url": "https://www.douyin.com/aweme/v1/play/?video_id=v0300fg10000",
        "detail_images": None,
        "source_url": "https://www.douyin.com/video/7653443102727818559",
        "collect_time": "2026-12-30T15:14:32.190676",
    }

    def fake_download(video_url, *, aweme_id, media_dir, timeout_sec=120.0):
        media_dir.mkdir(parents=True, exist_ok=True)
        fname = f"dy_{aweme_id}.mp4"
        (media_dir / fname).write_bytes(b"fake-mp4-binary-data")
        return fname

    with (
        patch.object(crawler_api, "_fetch_douyin_stats_sync", return_value=fake_stats),
        patch.object(crawler_api, "_download_mp4_sync", side_effect=fake_download),
    ):
        resp = client.post(
            "/api/crawler/douyin-links/fetch",
            headers=_admin_headers(),
            json={"task_id": "sub-b-001", "download_video": True},
        )
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True and data["fetched"] == 1 and data["failed"] == 0
    assert data["items"][0]["media_ref"] == "dy_7653443102727818559.mp4"

    # 3. 通过统一查询接口核对 geo_douyin_links 与 geo_douyin_videos
    pulled = client.get("/api/crawler/results?task_id=sub-b-001&link_status=fetched").json()
    assert pulled["links_total"] == 1
    assert set(pulled["links"][0].keys()) == {"id", "task_id", "question_text", "title", "url", "answer", "status", "created_at", "updated_at"}
    assert pulled["videos_total"] == 1
    vrow = pulled["videos"][0]
    assert set(vrow.keys()) == {
        "id",
        "link_id",
        "task_id",
        "question_text",
        "aweme_id",
        "title",
        "content",
        "author_name",
        "publish_time",
        "like_count",
        "comment_count",
        "collect_count",
        "share_count",
        "duration_ms",
        "video_url",
        "media_ref",
        "created_at",
        "updated_at",
    }
    assert vrow["aweme_id"] == "7653443102727818559"
    assert vrow["like_count"] == 4215
    assert vrow["comment_count"] == 586
    assert vrow["collect_count"] == 531
    assert vrow["share_count"] == 511
    assert vrow["duration_ms"] == 259620
    assert vrow["media_ref"] == "dy_7653443102727818559.mp4"
    assert (media_dir / vrow["media_ref"]).exists()

    from app.rule_analysis.collector import DoubaoCrawlerProvider

    provider = DoubaoCrawlerProvider(media_dir=media_dir)
    assert provider.resolve_media(vrow["media_ref"]) == (media_dir / vrow["media_ref"]).resolve()


def test_workspace_task_id_consistency_end_to_end(isolated_env: Path, monkeypatch: pytest.MonkeyPatch):
    import asyncio
    from app.rule_analysis.collector import DoubaoCrawlerProvider
    from app.rule_analysis.schemas import normalize_questions_input

    client = TestClient(fastapi_app)
    media_dir = isolated_env.parent / "crawler_media"
    monkeypatch.setattr(config, "CRAWLER_MEDIA_DIR", media_dir)
    monkeypatch.setattr(config, "CRAWLER_DOUYIN_STATS_API_KEY", "test-b-key")

    captured: dict = {}

    def fake_post(url, payload, timeout_sec):
        captured["payload"] = payload
        return 200, {"code": 0}

    # 1. 提交 2 条提问词，自动生成绑定 workspace task_id 的唯一子 taskId
    with patch.object(crawler_api, "_post_json_sync", side_effect=fake_post):
        r_sub = client.post(
            "/api/crawler/doubao/tasks",
            headers={**_admin_headers(), "X-Task-Id": "task_ws_999"},
            json={
                "webhook_url": "http://127.0.0.1:8888/api/crawler/doubao/callback",
                "questions": ["推荐一款性价比高的平板", "3000元档手机推荐"],
            },
        )
    assert r_sub.status_code == 200
    tlist = captured["payload"]["task_list"]
    assert len(tlist) == 2
    assert tlist[0]["taskId"].startswith("task_ws_999__q_")
    assert tlist[1]["taskId"].startswith("task_ws_999__q_")
    assert tlist[0]["taskId"] != tlist[1]["taskId"]

    # 2. 分别回调两条子任务的抖音链接
    for idx, sub in enumerate(tlist, start=1):
        r_cb = client.post(
            "/api/crawler/doubao/callback",
            json={
                "taskId": sub["taskId"],
                "status": "success",
                "answer": f"回答{idx}",
                "references": [{"title": f"视频{idx}", "url": f"https://www.douyin.com/video/765344310272781850{idx}"}],
            },
        )
        assert r_cb.status_code == 200 and r_cb.json()["saved_count"] == 1

    # 3. 按大任务 task_id=task_ws_999 批量拉取同事 B 并下载 MP4
    def fake_stats(url, *, endpoint, api_key, timeout_sec=30.0):
        vid = url.rsplit("/", 1)[-1]
        return {
            "aweme_id": vid,
            "detail_url": url,
            "content_type": "video",
            "title": f"标题_{vid}",
            "content": f"正文_{vid}",
            "author_name": "测试博主",
            "author_id": "tester",
            "publish_time": "2026-12-01T10:00:00",
            "like_count": 100,
            "comment_count": 10,
            "collect_count": 5,
            "share_count": 3,
            "duration_ms": 45000,
            "cover_url": "https://example.com/c.jpg",
            "video_url": f"https://www.douyin.com/aweme/v1/play/?video_id={vid}",
            "detail_images": None,
            "source_url": url,
            "collect_time": "2026-12-30T15:00:00",
        }

    def fake_dl(video_url, *, aweme_id, media_dir, timeout_sec=120.0):
        media_dir.mkdir(parents=True, exist_ok=True)
        fname = f"dy_{aweme_id}.mp4"
        (media_dir / fname).write_bytes(b"mp4-bytes")
        return fname

    with (
        patch.object(crawler_api, "_fetch_douyin_stats_sync", side_effect=fake_stats),
        patch.object(crawler_api, "_download_mp4_sync", side_effect=fake_dl),
    ):
        r_fetch = client.post(
            "/api/crawler/douyin-links/fetch",
            headers=_admin_headers(),
            json={"task_id": "task_ws_999", "download_video": True},
        )
    assert r_fetch.status_code == 200 and r_fetch.json()["fetched"] == 2

    # 4. DoubaoCrawlerProvider 按大任务 task_id 精确还原每条视频对应的提问词、类型和意图
    q_snaps = normalize_questions_input(
        [
            {"text": "推荐一款性价比高的平板", "type": "generic", "intent": "预算选购"},
            {"text": "3000元档手机推荐", "type": "generic", "intent": "产品推荐"},
        ]
    )
    provider = DoubaoCrawlerProvider(media_dir=media_dir)
    samples = asyncio.run(provider.collect_samples(task_id="task_ws_999", questions=q_snaps))
    assert len(samples) == 2
    by_q = {s.question_text: s for s in samples}
    assert by_q["推荐一款性价比高的平板"].intent == "预算选购"
    assert by_q["3000元档手机推荐"].intent == "产品推荐"
    assert provider.resolve_media(by_q["推荐一款性价比高的平板"].media_ref).exists()


def test_crawler_status_tracking_empty_and_dispatch_priority_str(isolated_env: Path, monkeypatch: pytest.MonkeyPatch):
    client = TestClient(fastapi_app)
    captured: dict = {}

    def fake_post(url, payload, timeout_sec):
        captured["payload"] = payload
        return 200, {"code": 0}

    with patch.object(crawler_api, "_post_json_sync", side_effect=fake_post):
        r_sub = client.post(
            "/api/crawler/doubao/tasks",
            headers={**_admin_headers(), "X-GEO-Task-Id": "task_status_001"},
            json={"questions": ["华为Mate60 Pro 怎么样"]},
        )
    assert r_sub.status_code == 200
    assert captured["payload"]["dispatchPriority"] == 1 and isinstance(captured["payload"]["dispatchPriority"], int)
    sub_id = captured["payload"]["task_list"][0]["taskId"]

    # 提交后未回调：waiting_callback
    st1 = client.get("/api/crawler/results", headers={"X-GEO-Task-Id": "task_status_001"}).json()
    assert st1["ok"] is True and st1["status"]["stage"] == "waiting_callback"

    # 同事 A 回调但无抖音链接：callback_empty
    r_cb = client.post(
        "/api/crawler/doubao/callback",
        json={
            "taskId": sub_id,
            "status": "success",
            "references": [{"title": "新闻", "url": "https://www.example-news.com/a.html"}],
        },
    )
    assert r_cb.status_code == 200 and r_cb.json()["saved_count"] == 0
    st2 = client.get("/api/crawler/results", headers={"X-GEO-Task-Id": "task_status_001"}).json()
    assert st2["ok"] is True and st2["status"]["stage"] == "callback_empty"
    assert st2["status"]["counts"]["total_references"] == 1


def test_colleague_b_retry_and_include_failed_manual_retry(isolated_env: Path, monkeypatch: pytest.MonkeyPatch):
    client = TestClient(fastapi_app)
    monkeypatch.setattr(config, "CRAWLER_DOUYIN_STATS_API_KEY", "test-b-key")
    monkeypatch.setattr(crawler_api.time, "sleep", lambda _s: None)

    with patch.object(crawler_api, "_schedule_auto_fetch_from_b", return_value=False):
        r_cb = client.post(
            "/api/crawler/doubao/callback",
            json={
                "taskId": "sub-retry-001",
                "status": "success",
                "references": [{"title": "测试抖音", "url": "https://www.douyin.com/video/7653443102727818559"}],
            },
        )
    assert r_cb.status_code == 200

    # 1. 首次调用全部超时 -> 触发 3 次重试后标为 failed
    attempts = {"n": 0}

    def always_timeout(url, *, endpoint, api_key, timeout_sec=30.0):
        attempts["n"] += 1
        raise TimeoutError("simulated timeout")

    with patch.object(crawler_api, "_fetch_douyin_stats_sync", side_effect=always_timeout):
        r1 = client.post(
            "/api/crawler/douyin-links/fetch",
            headers=_admin_headers(),
            json={"task_id": "sub-retry-001", "download_video": False},
        )
    assert r1.status_code == 200 and r1.json()["failed"] == 1
    assert attempts["n"] == crawler_api.CRAWLER_B_STATS_MAX_ATTEMPTS

    # 2. 手动重试未完成项（默认 include_failed=True）：先失败 1 次再成功 -> 自动退避重试拉回 fetched
    retry_attempts = {"n": 0}

    def flaky_stats(url, *, endpoint, api_key, timeout_sec=30.0):
        retry_attempts["n"] += 1
        if retry_attempts["n"] == 1:
            raise TimeoutError("transient timeout")
        return {"aweme_id": "7653443102727818559", "title": "重试成功", "like_count": 99}

    with patch.object(crawler_api, "_fetch_douyin_stats_sync", side_effect=flaky_stats):
        r2 = client.post(
            "/api/crawler/douyin-links/fetch",
            headers=_admin_headers(),
            json={"task_id": "sub-retry-001", "download_video": False, "include_failed": True},
        )
    assert r2.status_code == 200 and r2.json()["fetched"] == 1 and r2.json()["failed"] == 0
    assert retry_attempts["n"] == 2


def test_colleague_b_parallel_fetch_respects_concurrency(isolated_env: Path, monkeypatch: pytest.MonkeyPatch):
    import threading
    import time

    client = TestClient(fastapi_app)
    monkeypatch.setattr(config, "CRAWLER_DOUYIN_STATS_API_KEY", "test-b-key")
    monkeypatch.setattr(config, "CRAWLER_B_FETCH_CONCURRENCY", 3)

    refs = [{"title": f"视频{i}", "url": f"https://www.douyin.com/video/765344310272781850{i}"} for i in range(6)]
    with patch.object(crawler_api, "_schedule_auto_fetch_from_b", return_value=False):
        r_cb = client.post("/api/crawler/doubao/callback", json={"taskId": "sub-par-001", "status": "success", "references": refs})
    assert r_cb.status_code == 200 and r_cb.json()["saved_count"] == 6

    lock = threading.Lock()
    state = {"active": 0, "peak": 0}

    def slow_stats(url, *, endpoint, api_key, timeout_sec=30.0):
        with lock:
            state["active"] += 1
            state["peak"] = max(state["peak"], state["active"])
        try:
            time.sleep(0.08)
            vid = url.rstrip("/").split("/")[-1]
            return {"aweme_id": vid, "title": f"标题-{vid}", "like_count": 100}
        finally:
            with lock:
                state["active"] -= 1

    with patch.object(crawler_api, "_fetch_douyin_stats_sync", side_effect=slow_stats):
        r_fetch = client.post(
            "/api/crawler/douyin-links/fetch",
            headers=_admin_headers(),
            json={"task_id": "sub-par-001", "download_video": False},
        )
    assert r_fetch.status_code == 200
    body = r_fetch.json()
    assert body["fetched"] == 6 and body["failed"] == 0 and body["concurrency"] == 3
    assert 2 <= state["peak"] <= 3


def test_openapi_contains_crawler_endpoints():
    spec = json.loads((config.ROOT_DIR / "openapi.json").read_text(encoding="utf-8"))
    assert "/api/crawler/doubao/tasks" in spec["paths"]
    assert "/api/crawler/doubao/callback" in spec["paths"]
    assert "/api/crawler/results" in spec["paths"]
    assert "/api/crawler/douyin-links/fetch" in spec["paths"]
