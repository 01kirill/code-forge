import logging
from datetime import timedelta
from uuid import uuid4

from codeforge.common.contracts import (
    Document,
    Problem,
    SubmissionLimiter,
    User,
    queue_age,
)
from codeforge.education.application.content import Content
from codeforge.education.application.ports import (
    EducationData,
    EducationRepository,
    JudgementQueue,
    PracticeLimiter,
    SubmissionDraft,
    SubmissionResults,
)
from codeforge.education.application.progress import Progress
from codeforge.education.application.views import now
from codeforge.education.domain import LESSON_XP, Verdict, changes, grant, task_xp

logger = logging.getLogger(__name__)


def public_submission(doc: Document) -> Document:
    fields = (
        "id",
        "user_id",
        "task_id",
        "lesson_id",
        "task_title",
        "course_slug",
        "language",
        "code",
        "submitted_at",
        "state",
        "result",
    )
    return {key: doc[key] for key in fields if key in doc}


class Submissions:
    def __init__(
        self,
        store: EducationRepository,
        content: Content,
        progress: Progress,
        limiter: SubmissionLimiter,
        practice: PracticeLimiter,
    ) -> None:
        self.store = store
        self.content = content
        self.progress = progress
        self.limiter = limiter
        self.practice = practice

    async def create(self, task_id: str, data: SubmissionDraft, user: User) -> Document:
        lesson, _ = await self.content.lesson(data.lesson_id, user)
        if lesson.get("task_id") != task_id:
            raise Problem(404, "task_missing", "Задача не найдена")
        task = await self.content.task(task_id)
        if data.language not in task["templates"]:
            raise Problem(422, "language", "Этот язык не поддерживается задачей")
        if data.practice:
            await self.practice.check_practice(user)
        else:
            await self.limiter.check(user)

        async def save(tx: EducationData) -> Document:
            await tx.reserve_submission()
            sequence = await tx.next_sequence(user.id)
            at = now()
            doc = {
                "id": uuid4().hex,
                "task_id": task_id,
                "version": task["id"],
                "task_title": task["title"],
                "difficulty": task["difficulty"],
                "lesson_id": data.lesson_id,
                "course_slug": lesson["course_slug"],
                "user_id": user.id,
                "timezone": user.timezone,
                "language": data.language,
                "code": data.code,
                "practice": data.practice,
                "sequence": sequence,
                "state": "queued",
                "submitted_at": at,
                "dispatch_after": at,
            }
            if data.practice:
                doc.update(stdin=data.stdin, expires_at=at + timedelta(minutes=10))
            await tx.add_submission(doc)
            return public_submission(doc)

        return await self.store.transaction(save)

    async def get(self, id_: str, user: User) -> Document:
        doc = await self.store.submission(id_, user.id)
        if doc is None:
            raise Problem(404, "submission_missing", "Попытка не найдена")
        return public_submission(doc)

    async def list(
        self,
        user: User,
        task_id: str | None = None,
        offset: int = 0,
    ) -> list[Document]:
        return [
            {
                key: value
                for key, value in public_submission(doc).items()
                if key != "code"
            }
            for doc in await self.store.submissions(user.id, task_id, offset)
        ]

    async def dispatch(self, queue: JudgementQueue) -> None:
        at = now()
        async for doc in self.store.due_submissions(at):
            await queue.publish(
                "judge.request",
                {
                    "id": doc["id"],
                    "task_id": doc["task_id"],
                    "version": doc["version"],
                    "language": doc["language"],
                    "code": doc["code"],
                    "practice": doc["practice"],
                    "stdin": doc.get("stdin"),
                    "reply": "judge.result.education",
                    "submitted_at": doc["submitted_at"].isoformat(),
                },
            )
            await self.store.schedule_dispatch(
                doc["id"],
                doc["dispatch_after"],
                at + timedelta(seconds=45),
            )

    async def report_queue(self) -> None:
        depth, oldest = await self.store.queue_status()
        age = queue_age(oldest, now())
        if depth >= 50 or age >= 30:
            logger.warning(
                "Education judging queue: depth=%s oldest_seconds=%s", depth, age
            )

    async def apply_result(self, key: str, event: Document) -> None:
        async def save(tx: SubmissionResults) -> None:
            attempt = await tx.finish_submission(event["id"], event["result"])
            if attempt is None:
                return
            await tx.add_notification(
                {
                    "id": f"submission.result:{event['id']}",
                    "user_id": attempt["user_id"],
                    "type": "submission.result",
                    "payload": {
                        "id": event["id"],
                        "result": event["result"],
                        "practice": attempt["practice"],
                    },
                    "created_at": now(),
                    "read": False,
                }
            )
            if attempt["practice"]:
                return

            profile = await tx.profile_for_result(attempt["user_id"])
            assert profile is not None
            before = {
                "xp": profile["xp"],
                "achievements": profile.get("achievements", {}).copy(),
            }
            progress = profile.setdefault("task_progress", {}).setdefault(
                attempt["task_id"], {"sequence": 0, "failures": 0}
            )
            async for item in tx.task_history(
                attempt["user_id"], attempt["task_id"], progress["sequence"]
            ):
                if item["state"] == "queued":
                    break
                progress["sequence"] = item["sequence"]
                verdict = item["result"]["verdict"]
                if verdict == Verdict.TECHNICAL:
                    continue
                if verdict != Verdict.AC:
                    progress["failures"] += 1
                    continue
                was_solved = item["task_id"] in profile.get("solved", {})
                at, zone = item["submitted_at"], item["timezone"]
                grant(
                    profile,
                    "task",
                    item["task_id"],
                    task_xp(item["difficulty"], progress["failures"]),
                    at,
                    zone,
                    first_try=progress["failures"] == 0,
                )
                if not was_solved:
                    profile["solved"][item["task_id"]]["lesson_id"] = item["lesson_id"]
                grant(profile, "lesson", item["lesson_id"], LESSON_XP, at, zone)
            update = changes(before, profile)
            await tx.save_profile(profile)
            await self.progress.save_notifications(tx, attempt["user_id"], update)

        await self.store.transaction(save)
