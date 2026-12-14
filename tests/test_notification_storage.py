from copy import deepcopy
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from codeforge.education.application.submissions import Submissions
from codeforge.education.infrastructure.mongo import MongoEducationData


async def test_result_and_notification_commit_together_and_retry() -> None:
    class Store:
        def __init__(self) -> None:
            self.attempt: dict[str, Any] = {
                "id": "attempt",
                "user_id": "user",
                "practice": True,
                "state": "queued",
            }
            self.notifications: list[dict[str, Any]] = []
            self.fail = True

        async def transaction(self, operation: Any) -> Any:
            attempt, notifications = (
                deepcopy(self.attempt),
                deepcopy(self.notifications),
            )
            try:
                return await operation(self)
            except Exception:
                self.attempt, self.notifications = attempt, notifications
                raise

        async def finish_submission(self, id_: str, result: Any) -> Any:
            if self.attempt["state"] != "queued":
                return None
            self.attempt.update(state="done", result=result)
            return self.attempt

        async def add_notification(self, notification: Any) -> None:
            if self.fail:
                raise RuntimeError("storage unavailable")
            self.notifications.append(notification)

    store = Store()
    service = Submissions(
        store,  # type: ignore[arg-type]
        MagicMock(),
        MagicMock(),
        MagicMock(),
        MagicMock(),
    )
    event = {"id": "attempt", "result": {"verdict": "AC"}}
    with pytest.raises(RuntimeError, match="storage unavailable"):
        await service.apply_result("", event)
    assert store.attempt["state"] == "queued"
    assert not store.notifications

    store.fail = False
    await service.apply_result("", event)
    assert store.attempt["state"] == "done"
    assert len(store.notifications) == 1
    assert store.notifications[0]["payload"]["result"] == event["result"]
    await service.apply_result("", event)
    assert len(store.notifications) == 1


async def test_mongo_notification_uses_transaction_session() -> None:
    client = MagicMock()
    client.education.notifications.insert_one = AsyncMock()
    session = MagicMock()
    store = MongoEducationData(client, session)
    await store.add_notification({"id": "n", "user_id": "u"})
    client.education.notifications.insert_one.assert_awaited_once_with(
        {"_id": "n", "user_id": "u"}, session=session
    )


async def test_contest_reward_notifications_are_atomic_and_idempotent() -> None:
    from codeforge.education.application.progress import Progress

    class Store:
        def __init__(self) -> None:
            self.profile: dict[str, Any] = {"id": "u", "xp": 0}
            self.notifications: list[dict[str, Any]] = []
            self.fail = True

        async def transaction(self, operation: Any) -> Any:
            profile, notifications = (
                deepcopy(self.profile),
                deepcopy(self.notifications),
            )
            try:
                return await operation(self)
            except Exception:
                self.profile, self.notifications = profile, notifications
                raise

        async def find_profile(self, user_id: str) -> Any:
            return self.profile

        async def save_profile(self, profile: Any) -> None:
            self.profile = profile

        async def add_notification(self, notification: Any) -> None:
            if self.fail and notification["type"] == "contest.reward":
                raise RuntimeError("write failed")
            self.notifications.append(notification)

    store = Store()
    live = MagicMock()
    live.send = AsyncMock()
    progress = Progress(store, MagicMock(), live)  # type: ignore[arg-type]
    event = {
        "id": "c",
        "finished_at": "2026-01-01T00:00:00+00:00",
        "rows": [{"id": "u", "name": "User", "place": 1, "solved": 1}],
    }
    with pytest.raises(RuntimeError, match="write failed"):
        await progress.prize(event)
    assert store.profile["xp"] == 0
    assert store.notifications == []
    live.send.assert_not_awaited()

    store.fail = False
    await progress.prize(event)
    await progress.prize(event)
    assert store.profile["xp"] == 100
    assert {item["type"] for item in store.notifications} == {
        "level.up",
        "achievement.unlocked",
        "contest.reward",
    }
    assert len(store.notifications) == 3


async def test_notification_dispatch_retries_and_preserves_event_identity() -> None:
    from datetime import UTC, datetime, timedelta

    from codeforge.education.application.progress import Progress

    class Store:
        def __init__(self) -> None:
            self.row: dict[str, Any] = {
                "id": "n",
                "user_id": "u",
                "type": "level.up",
                "payload": {"level": 2, "xp": 100},
            }
            self.clock = datetime(2026, 1, 1, tzinfo=UTC)
            self.lease = ""
            self.until = self.clock
            self.published = False

        async def claim_notification(self, lease: str, at: Any, until: Any) -> Any:
            if self.published or self.until > at:
                return None
            self.lease, self.until = lease, until
            return self.row

        async def finish_notification(self, id_: str, lease: str, at: Any) -> None:
            if id_ == self.row["id"] and lease == self.lease:
                self.published = True

    store = Store()
    live = MagicMock()
    live.send = AsyncMock(side_effect=[RuntimeError("redis unavailable"), None])
    progress = Progress(store, MagicMock(), live)  # type: ignore[arg-type]
    from unittest.mock import patch

    with patch(
        "codeforge.education.application.progress.now", side_effect=lambda: store.clock
    ):
        with pytest.raises(RuntimeError, match="redis unavailable"):
            await progress.dispatch_notifications()
        first_lease = store.lease
        assert not store.published
        await progress.dispatch_notifications()
        assert live.send.await_count == 1
        store.clock += timedelta(seconds=31)
        await progress.dispatch_notifications()
        assert store.published
        assert store.lease != first_lease
        await progress.dispatch_notifications()
    assert live.send.await_count == 2
    live.send.assert_awaited_with(
        "edu:user:u", "level.up", level=2, xp=100, notification_id="n"
    )


async def test_mongo_notification_lease_guards_claim_and_completion() -> None:
    from datetime import UTC, datetime, timedelta

    client = MagicMock()
    notifications = client.education.notifications
    notifications.find_one_and_update = AsyncMock(return_value=None)
    notifications.update_one = AsyncMock()
    store = MongoEducationData(client)
    at = datetime(2026, 1, 1, tzinfo=UTC)
    assert (
        await store.claim_notification("lease", at, at + timedelta(seconds=30)) is None
    )
    args, kwargs = notifications.find_one_and_update.await_args
    assert args[0]["published_at"] == {"$exists": False}
    assert args[0]["$or"][1] == {"lease_until": {"$lte": at}}
    assert kwargs["session"] is None
    await store.finish_notification("n", "lease", at)
    args, _ = notifications.update_one.await_args
    assert args[0] == {"_id": "n", "lease": "lease", "published_at": {"$exists": False}}


async def test_contest_result_notification_rolls_back_and_is_idempotent() -> None:
    from contextlib import asynccontextmanager
    from datetime import UTC, datetime
    from uuid import uuid4

    from codeforge.contest.application.rooms import Contests

    contest, user, attempt = uuid4(), uuid4(), uuid4()

    class Store:
        def __init__(self) -> None:
            self.done = False
            self.notifications: list[Any] = []
            self.fail = True

        @asynccontextmanager
        async def transaction(self) -> Any:
            state = deepcopy((self.done, self.notifications))
            try:
                yield self
            except Exception:
                self.done, self.notifications = state
                raise

        async def attempt(self, id_: Any) -> Any:
            return {"contest_id": contest, "user_id": user, "label": "A"}

        async def room(self, id_: Any, *, lock: bool = False) -> Any:
            return {"start_at": datetime(2026, 1, 1, tzinfo=UTC)}

        async def record_result(self, id_: Any, result: Any) -> bool:
            if self.done:
                return False
            self.done = True
            return True

        async def members(self, id_: Any) -> list[Any]:
            return []

        async def cells(self, id_: Any) -> list[Any]:
            return []

        async def verdicts(self, *args: Any) -> list[Any]:
            return []

        async def save_cell(self, *args: Any) -> None:
            pass

        async def bump(self, id_: Any) -> int:
            return 1

        async def add_notifications(self, *args: Any) -> None:
            if self.fail:
                raise RuntimeError("write failed")
            self.notifications.append(args)

    store = Store()
    events, cache = MagicMock(), MagicMock()
    events.send, cache.save = AsyncMock(), AsyncMock()
    service = Contests(store, MagicMock(), cache, events, MagicMock())  # type: ignore[arg-type]
    event = {"id": str(attempt), "result": {"verdict": "AC"}}
    with pytest.raises(RuntimeError, match="write failed"):
        await service.result("", event)
    assert not store.done and not store.notifications
    store.fail = False
    await service.result("", event)
    await service.result("", event)
    assert len(store.notifications) == 1
    assert store.notifications[0] == (
        contest,
        "submission.result",
        {"id": str(attempt), "result": event["result"]},
        user,
    )


async def test_contest_notification_insert_snapshots_participants() -> None:
    from uuid import uuid4

    from codeforge.contest.infrastructure.postgres import PostgresContestData

    conn = MagicMock()
    conn.execute = AsyncMock()
    contest, user = uuid4(), uuid4()
    await PostgresContestData(conn).add_notifications(contest, "started", {}, user)
    args = conn.execute.await_args.args
    assert "FROM participants" in args[0]
    assert "user_id=$4" in args[0]
    assert args[1:] == (contest, "started", {}, user)


async def test_contest_tick_records_start_and_finish_once() -> None:
    from contextlib import asynccontextmanager
    from datetime import UTC, datetime, timedelta
    from uuid import uuid4

    from codeforge.contest.application.rooms import Contests

    at = datetime(2026, 1, 1, tzinfo=UTC)
    started, ended = uuid4(), uuid4()
    tx = MagicMock()
    tx.due_rooms = AsyncMock(
        return_value=[
            {
                "id": started,
                "state": "countdown",
                "start_at": at - timedelta(seconds=1),
                "end_at": at + timedelta(minutes=5),
            },
            {
                "id": ended,
                "state": "running",
                "start_at": at - timedelta(minutes=6),
                "end_at": at - timedelta(minutes=1),
            },
        ]
    )
    tx.clock = AsyncMock(return_value=at)
    tx.pending = AsyncMock(return_value=1)
    tx.set_state = AsyncMock()
    tx.add_notifications = AsyncMock()

    @asynccontextmanager
    async def transaction() -> Any:
        yield tx

    repo, live = MagicMock(), MagicMock()
    repo.transaction = transaction
    live.send = AsyncMock()
    service = Contests(repo, MagicMock(), MagicMock(), live, MagicMock())
    await service.tick()
    assert tx.add_notifications.await_args_list == [
        ((started, "started", {}),),
        ((ended, "finished", {"final": False, "pending": 1}),),
    ]


async def test_contest_dispatch_retries_expired_lease_and_fences_old_worker() -> None:
    from contextlib import asynccontextmanager
    from uuid import uuid4

    from codeforge.contest.application.rooms import Contests

    contest, user = uuid4(), uuid4()

    class Store:
        def __init__(self) -> None:
            self.lease: Any = None
            self.expired = True
            self.published = False

        @asynccontextmanager
        async def transaction(self) -> Any:
            yield self

        async def claim_notification(self, lease: Any) -> Any:
            if self.published or not self.expired:
                return None
            self.lease, self.expired = lease, False
            return {
                "id": 1,
                "contest_id": contest,
                "user_id": user,
                "kind": "started",
                "payload": {},
            }

        async def finish_notification(self, id_: int, lease: Any) -> None:
            if lease == self.lease:
                self.published = True

    store = Store()
    live = MagicMock()
    live.send = AsyncMock(side_effect=[RuntimeError("redis unavailable"), None])
    service = Contests(store, MagicMock(), MagicMock(), live, MagicMock())  # type: ignore[arg-type]
    with pytest.raises(RuntimeError, match="redis unavailable"):
        await service.dispatch_notifications()
    old_lease = store.lease
    await service.dispatch_notifications()
    assert live.send.await_count == 1
    store.expired = True

    async def send_after_stale_worker(*args: Any, **kwargs: Any) -> None:
        await store.finish_notification(1, old_lease)
        assert not store.published

    live.send.side_effect = send_after_stale_worker
    await service.dispatch_notifications()
    assert store.published and store.lease != old_lease
    assert live.send.await_count == 3
    live.send.assert_any_await(
        f"contest:{contest}:user:{user}", "started", notification_id="contest:1"
    )
    live.send.assert_any_await(
        f"contest:user:{user}", "started", notification_id="contest:1"
    )


async def test_contest_claim_and_finish_use_lease_guards() -> None:
    from uuid import uuid4

    from codeforge.contest.infrastructure.postgres import PostgresContestData

    conn = MagicMock()
    conn.fetchrow = AsyncMock(return_value=None)
    conn.execute = AsyncMock()
    store = PostgresContestData(conn)
    lease = uuid4()
    assert await store.claim_notification(lease) is None
    query = conn.fetchrow.await_args.args[0]
    assert (
        "FOR UPDATE SKIP LOCKED" in query and "lease_until<=clock_timestamp()" in query
    )
    await store.finish_notification(1, lease)
    args = conn.execute.await_args.args
    assert "id=$1 AND lease=$2" in args[0]
    assert args[1:] == (1, lease)


async def test_education_notification_http_requires_user_and_scopes_actions() -> None:
    import httpx
    from codeforge.common.contracts import User
    from codeforge.common.http import application
    from codeforge.common.security import signed_in
    from codeforge.education.application.progress import Progress
    from codeforge.education.presentation.http import router

    store = MagicMock()
    store.notifications = AsyncMock(return_value=[{"id": "n", "read": False}])
    store.read_notification = AsyncMock(side_effect=[True, False])
    store.delete_notification = AsyncMock(side_effect=[False, True])
    app = application("test", MagicMock())
    app.include_router(router)
    app.state.progress = Progress(store, MagicMock(), MagicMock())
    user = User("owner", "User", "student", "UTC", 1, "sid")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.get("/api/edu/notifications")).status_code == 401
        app.dependency_overrides[signed_in] = lambda: user
        response = await client.get("/api/edu/notifications?offset=2")
        assert response.json() == [{"id": "n", "read": False}]
        store.notifications.assert_awaited_once_with("owner", 2, None)
        response = await client.get(
            "/api/edu/notifications",
            params={"before_time": "2026-01-01T00:00:00Z", "before_id": "n"},
        )
        assert response.status_code == 200
        assert store.notifications.await_args.args[2][1] == "n"
        assert (
            await client.get("/api/edu/notifications?before_id=n")
        ).status_code == 422
        assert (
            await client.get(
                "/api/edu/notifications?before_time=2026-01-01T00:00:00&before_id=n"
            )
        ).status_code == 422
        assert (await client.get("/api/edu/notifications?offset=-1")).status_code == 422
        assert (await client.patch("/api/edu/notifications/n/read")).status_code == 204
        assert (
            await client.patch("/api/edu/notifications/other/read")
        ).status_code == 404
        assert (await client.delete("/api/edu/notifications/other")).status_code == 404
        assert (await client.delete("/api/edu/notifications/n")).status_code == 204
        store.read_notification.assert_any_await("owner", "other")
        store.delete_notification.assert_any_await("owner", "other")


async def test_education_notification_mongo_filters_owner_and_read_is_idempotent() -> (
    None
):
    client = MagicMock()
    collection = client.education.notifications
    collection.update_one = AsyncMock(
        return_value=MagicMock(matched_count=1, modified_count=0)
    )
    collection.delete_one = AsyncMock(return_value=MagicMock(deleted_count=0))
    store = MongoEducationData(client)
    assert await store.read_notification("owner", "n")
    collection.update_one.assert_awaited_once_with(
        {"_id": "n", "user_id": "owner"}, {"$set": {"read": True}}, session=None
    )
    assert not await store.delete_notification("owner", "n")
    collection.delete_one.assert_awaited_once_with(
        {"_id": "n", "user_id": "owner"}, session=None
    )


async def test_education_notification_cursor_scopes_and_breaks_timestamp_ties() -> None:
    from datetime import UTC, datetime

    client = MagicMock()
    collection = client.education.notifications
    query_cursor = collection.find.return_value.sort.return_value.skip.return_value
    cursor = query_cursor.limit.return_value
    cursor.__aiter__.return_value = []
    timestamp = datetime(2026, 1, 1, tzinfo=UTC)
    assert (
        await MongoEducationData(client).notifications("owner", 0, (timestamp, "n"))
        == []
    )
    query = collection.find.call_args.args[0]
    assert query == {
        "user_id": "owner",
        "$or": [
            {"created_at": {"$lt": timestamp}},
            {"created_at": timestamp, "_id": {"$lt": "n"}},
        ],
    }
    collection.find.return_value.sort.assert_called_once_with(
        [("created_at", -1), ("_id", -1)]
    )


async def test_contest_notification_http_requires_user_and_scopes_actions() -> None:
    from contextlib import asynccontextmanager
    from uuid import uuid4

    import httpx
    from codeforge.common.contracts import User
    from codeforge.common.http import application
    from codeforge.common.security import signed_in
    from codeforge.contest.application.rooms import Contests
    from codeforge.contest.presentation.http import router

    data = MagicMock()
    data.notifications = AsyncMock(return_value=[{"id": "1", "read": False}])
    data.read_notification = AsyncMock(side_effect=[True, False])
    data.delete_notification = AsyncMock(side_effect=[False, True])

    @asynccontextmanager
    async def connection() -> Any:
        yield data

    repository = MagicMock()
    repository.read.side_effect = connection
    repository.transaction.side_effect = connection
    app = application("test", MagicMock())
    app.include_router(router)
    app.state.contests = Contests(
        repository, MagicMock(), MagicMock(), MagicMock(), MagicMock()
    )
    user_id = uuid4()
    user = User(str(user_id), "User", "student", "UTC", 1, "sid")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.get("/api/contest/notifications")).status_code == 401
        app.dependency_overrides[signed_in] = lambda: user
        response = await client.get("/api/contest/notifications?offset=2")
        assert response.json() == [{"id": "1", "read": False}]
        data.notifications.assert_awaited_once_with(user_id, 2, None)
        response = await client.get("/api/contest/notifications?before=51")
        assert response.status_code == 200
        data.notifications.assert_awaited_with(user_id, 0, 51)
        assert (
            await client.get("/api/contest/notifications?before=0")
        ).status_code == 422
        assert (
            await client.get("/api/contest/notifications?before=9223372036854775808")
        ).status_code == 422
        assert (
            await client.get("/api/contest/notifications?offset=-1")
        ).status_code == 422
        assert (
            await client.patch("/api/contest/notifications/1/read")
        ).status_code == 204
        assert (
            await client.patch("/api/contest/notifications/2/read")
        ).status_code == 404
        assert (await client.delete("/api/contest/notifications/2")).status_code == 404
        assert (await client.delete("/api/contest/notifications/1")).status_code == 204
        assert (
            await client.delete("/api/contest/notifications/9223372036854775808")
        ).status_code == 422
        data.read_notification.assert_any_await(user_id, 2)
        data.delete_notification.assert_any_await(user_id, 2)


async def test_contest_notification_queries_are_scoped_to_owner() -> None:
    from uuid import uuid4

    from codeforge.contest.infrastructure.postgres import PostgresContestData

    conn = MagicMock()
    conn.fetch = AsyncMock(return_value=[])
    conn.fetchval = AsyncMock(side_effect=[1, None])
    store = PostgresContestData(conn)
    user = uuid4()
    assert await store.notifications(user, 0) == []
    assert "WHERE user_id=$1" in conn.fetch.await_args.args[0]
    assert await store.notifications(user, 0, 51) == []
    query, owner, offset, before = conn.fetch.await_args.args
    assert "id < $3" in query and (owner, offset, before) == (user, 0, 51)
    assert await store.read_notification(user, 1)
    query, id_, owner = conn.fetchval.await_args.args
    assert "user_id=$2" in query and "COALESCE(read_at, now())" in query
    assert (id_, owner) == (1, user)
    assert not await store.delete_notification(user, 1)
    query, id_, owner = conn.fetchval.await_args.args
    assert "user_id=$2" in query
    assert (id_, owner) == (1, user)


async def test_contest_notification_socket_authenticates_and_uses_user_channel(
    monkeypatch: Any,
) -> None:
    from codeforge.common.contracts import Problem, User
    from codeforge.contest.presentation import http

    ws = MagicMock()
    ws.close = AsyncMock()
    user = User("user-id", "User", "student", "UTC", 1, "sid")
    authenticate = AsyncMock(return_value=user)
    forward = AsyncMock()
    monkeypatch.setattr(http, "socket_user", authenticate)
    monkeypatch.setattr(http, "stream", forward)
    await http.notification_events(ws)
    forward.assert_awaited_once_with(ws, user, "contest:user:user-id")

    authenticate.side_effect = Problem(401, "session", "Unauthorized")
    forward.reset_mock()
    await http.notification_events(ws)
    ws.close.assert_awaited_once_with(code=4401)
    forward.assert_not_awaited()
