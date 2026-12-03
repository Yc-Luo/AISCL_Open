"""Builder tests with an isolated Mongo query/projection and storage boundary."""

import csv
import io
import json
import zipfile
import zlib
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from bson import ObjectId

from app.services import teacher_course_export_archive as builder


DAY = date(2026, 6, 4)
START = datetime(2026, 6, 3, 16, tzinfo=timezone.utc)
END = START + timedelta(days=1)


def _value(row, key):
    for piece in key.split("."):
        row = row.get(piece) if isinstance(row, dict) else None
    return row


def _matches(row, query):
    for field, wanted in query.items():
        if field == "$or":
            if not any(_matches(row, branch) for branch in wanted):
                return False
            continue
        actual = _value(row, field)
        if not isinstance(wanted, dict):
            if actual != wanted:
                return False
            continue
        for op, value in wanted.items():
            if op == "$in" and actual not in value:
                return False
            if op == "$nin" and actual in value:
                return False
            if op == "$ne" and type(actual) is type(value) and actual == value:
                return False
            if op == "$gte" and (actual is None or actual < value):
                return False
            if op == "$lt" and (actual is None or actual >= value):
                return False
            if op == "$lte" and (actual is None or actual > value):
                return False
            if op == "$type" and not isinstance(actual, {"array": list, "binData": bytes}[value]):
                return False
            assert op in {"$in", "$nin", "$ne", "$gte", "$lt", "$lte", "$type"}
    return True


def _project(row, fields):
    result = {"_id": row["_id"]}
    for field in fields:
        key, _, child = field.partition(".")
        if key not in row:
            continue
        value = row[key]
        if not child:
            result[key] = value
        elif isinstance(value, list):
            result[key] = [{child: item[child]} for item in value if child in item]
        elif isinstance(value, dict) and _value(value, child) is not None:
            destination = result.setdefault(key, {})
            parts = child.split(".")
            for part in parts[:-1]:
                destination = destination.setdefault(part, {})
            destination[parts[-1]] = _value(value, child)
    return result


@pytest.fixture
def store(monkeypatch):
    records = defaultdict(list)
    calls = []

    def collection(model):
        def selected(query, sort):
            rows = [row for row in records[model] if _matches(row, query)]
            for key, direction in reversed(sort):
                rows.sort(key=lambda row: row.get(key), reverse=direction < 0)
            return rows

        def find(query, fields):
            calls.append((model, query, fields))
            order = []

            def sort(key, direction):
                order.append((key, direction))
                return cursor

            async def to_list(length):
                return [_project(row, fields) for row in selected(query, order)][:length]

            cursor = SimpleNamespace(to_list=to_list, sort=sort)
            return cursor

        async def find_one(query, fields, sort):
            calls.append((model, query, fields))
            rows = selected(query, sort)
            return _project(rows[0], fields) if rows else None

        return SimpleNamespace(find=find, find_one=find_one)

    for model in (
        builder.ChatLog,
        builder.CollaborationSnapshot,
        builder.Document,
        builder.DocumentVersion,
        builder.InquirySnapshot,
        builder.Project,
        builder.ResearchEvent,
        builder.Resource,
        builder.Task,
        builder.TaskSubmissionArtifact,
        builder.User,
        builder.WikiItem,
    ):
        monkeypatch.setattr(
            model, "get_motor_collection", lambda model=model: collection(model)
        )
    monkeypatch.setattr(
        builder.mongodb,
        "get_database",
        lambda: {
            "document_update_stream": collection("document_update_stream"),
        },
    )

    def add(model, **fields):
        row = {"_id": ObjectId(), **fields}
        records[model].append(row)
        return str(row["_id"])

    return SimpleNamespace(add=add, records=records, calls=calls)


@pytest.fixture
def classroom(store):
    student = store.add(
        builder.User, username="'=name", role="student", email="private@example.org"
    )
    idle = store.add(builder.User, username="Idle", role="student")
    course = SimpleNamespace(
        id=ObjectId(),
        name="Class",
        teacher_id=str(ObjectId()),
        students=[student, idle],
    )
    project = store.add(
        builder.Project,
        name="  =group",
        course_id=str(course.id),
        owner_id=student,
        members=[{"user_id": idle, "private": "no"}],
        experiment_version={
            "group_condition": "configured",
            "prompts": "private prompt",
        },
    )
    return SimpleNamespace(course=course, project=project, student=student, idle=idle)


async def collect(classroom, profile, **filters):
    params = dict(
        project_ids=[classroom.project],
        from_date=None,
        through_date=None,
        stage_id=None,
    )
    return await builder.collect_teacher_export(
        classroom.course, profile=profile, **(params | filters)
    )


def _tables(data):
    return data["tables"][data["groups"][0]["case_id"]]


def _csv(archive, path):
    return list(
        csv.DictReader(io.StringIO(archive.read(path).decode("utf-8-sig"), newline=""))
    )


async def test_participation_rechecks_snapshot_course_and_public_visibility(
    store, classroom, tmp_path
):
    cross_course = store.add(builder.Project, course_id=str(ObjectId()))
    template = store.add(
        builder.Project, course_id=str(classroom.course.id), is_template=True
    )
    later = store.add(builder.Project, course_id=str(classroom.course.id))
    empty = await collect(classroom, "participation", project_ids=[])
    assert empty["groups"] == [] and store.calls == []

    for project in [cross_course, template, later]:
        store.add(
            builder.ChatLog,
            project_id=project,
            created_at=START,
            message_type="text",
            content="outside scope",
        )
    for content, metadata, created_at, kind in (
        (" \t=first", {"stage_id": "inquiry"}, START, "text"),
        ("+last", {}, END - timedelta(milliseconds=1), "text"),
        ("next day", {}, END, "text"),
        ("previous day", {}, START - timedelta(milliseconds=1), "text"),
        ("help request", {"teacher_help_request": True}, START, "text"),
        ("private reply", {"teacher_private_reply": True}, START, "text"),
        ("private ai", {"visibility": "private"}, START, "ai"),
        (
            "private tutor attachment",
            {"file_info": {"filename": "private tutor.pdf"}},
            START,
            "file",
        ),
    ):
        store.add(
            builder.ChatLog,
            project_id=classroom.project,
            user_id=classroom.student,
            created_at=created_at,
            message_type=kind,
            content=content,
            metadata=metadata,
        )
    data = await collect(
        classroom,
        "participation",
        project_ids=[cross_course, template, classroom.project],
        from_date=DAY,
        through_date=DAY,
        stage_id="application_solution",
    )
    assert [row["project_id"] for row in data["groups"]] == [classroom.project]
    assert data["filters"]["stage_id"] is None
    table = _tables(data)
    assert [row["content"] for row in table["discussion"]] == [" \t=first", "+last"]
    assert table["group_counts"][0]["public_messages"] == 2
    assert {
        row["display_name"]: row["public_messages"] for row in table["student_counts"]
    } == {"'=name": 2, "Idle": 0}
    assert not (
        {builder.ResearchEvent, builder.TaskSubmissionArtifact}
        & {call[0] for call in store.calls}
    )
    chat_projection = next(
        fields for model, _, fields in store.calls if model is builder.ChatLog
    )
    assert set(chat_projection) == {
        "user_id",
        "created_at",
        "message_type",
        "content",
        "metadata.stage_id",
        "metadata.experiment_version_id",
        "metadata.reply_to",
        "metadata.student_reply_to_ai",
    }

    path = tmp_path / "participation.zip"
    assert (
        builder.write_teacher_export(
            str(path),
            classroom.course,
            data,
            profile="participation",
            include_files=True,
        )
        == 0
    )
    with zipfile.ZipFile(path) as archive:
        groups = _csv(archive, "groups.csv")
        case = groups[0]["case_id"]
        assert groups[0]["group_name"] == "'  =group"
        assert case == data["groups"][0]["case_id"]
        assert [
            row["content"] for row in _csv(archive, f"groups/{case}/discussion.csv")
        ] == ["' \t=first", "'+last"]
        assert any(
            row["display_name"] == "''=name"
            for row in _csv(archive, f"groups/{case}/student_counts.csv")
        )
        assert (
            "remove exactly one initial apostrophe"
            in json.loads(archive.read("manifest.json"))["csv_policy"]
        )


async def test_research_stage_order_alignment_and_reserved_group_ai(
    store, classroom, tmp_path
):
    scope = {"project_id": classroom.project}
    document = store.add(
        builder.Document,
        **scope,
        scope="shared",
        title="Public",
        content="<p>public</p>",
        updated_at=END,
    )
    personal = store.add(
        builder.Document,
        **scope,
        scope="personal",
        title="private document",
        updated_at=START,
    )
    for doc_id in [document, personal]:
        store.add(
            builder.ResearchEvent,
            **scope,
            stage_id="inquiry",
            event_time=START,
            experiment_version_id="persisted version",
            event_domain="shared_record",
            event_type="shared_record_content_commit",
            actor_type="student",
            user_id=classroom.student,
            payload={"document_id": doc_id, "text": "opaque event text"},
        )
    store.add(
        builder.ResearchEvent,
        **scope,
        stage_id="inquiry",
        event_time=START,
        event_domain="dialogue",
        event_type="teacher_private_reply",
        actor_type="teacher",
        payload={"text": "private support"},
    )
    student_event = store.add(
        builder.ChatLog,
        **scope,
        message_type="text",
        content="Student",
        user_id=classroom.student,
        created_at=START,
        metadata={"stage_id": "meaning_exploration"},
    )
    assistant_event = store.add(
        builder.ChatLog,
        **scope,
        message_type="text",
        content="Assistant",
        user_id="ai_assistant",
        created_at=START,
        metadata={"stage_id": "inquiry", "experiment_version_id": "persisted version"},
    )
    auto_event = store.add(
        builder.ChatLog,
        **scope,
        message_type="ai",
        content="Auto prompt",
        user_id="auto_prompt:role",
        created_at=START,
        metadata={"stage_id": "inquiry"},
    )
    store.add(
        builder.ChatLog,
        **scope,
        message_type="text",
        content="Other stage",
        user_id=classroom.student,
        created_at=START,
        metadata={"stage_id": "revision"},
    )

    data = await collect(
        classroom,
        "research",
        from_date=DAY,
        through_date=DAY,
        stage_id="meaning_exploration",
    )
    table = _tables(data)
    events = table["event_sequence"]
    assert len(events) == 4
    assert [row["event_id"] for row in events] == sorted(
        row["event_id"] for row in events
    )
    assert [row["sequence_index"] for row in events] == [1, 2, 3, 4]
    assert {row["stage_id"] for row in events} == {"meaning_exploration"}
    by_object = {row["object_id"]: row for row in events}
    assert by_object[f"chat:{student_event}"]["event_type"] == "public_group_message"
    assert by_object[f"chat:{assistant_event}"]["event_type"] == "public_ai_message"
    assert by_object[f"chat:{auto_event}"]["event_type"] == "auto_group_prompt_send"
    assert (
        by_object[f"chat:{assistant_event}"]["actor_type"]
        == by_object[f"chat:{auto_event}"]["actor_type"]
        == "ai_assistant"
    )
    assert (
        by_object[f"document:{document}"]["experiment_version_id"]
        == "persisted version"
    )
    assert [row["object_id"] for row in table["documents"]] == [f"document:{document}"]
    assert table["documents"][0]["reference_only"] is True
    assert table["document_update_operations"] == []
    assert not any(model == "document_update_stream" for model, _, _ in store.calls)
    assert "private document" not in str(data) and "opaque event text" not in str(data)
    assert all(
        "payload" not in fields and "payload.text" not in fields
        for _, _, fields in store.calls
    )

    path = tmp_path / "research.zip"
    builder.write_teacher_export(
        str(path), classroom.course, data, profile="research", include_files=False
    )
    with zipfile.ZipFile(path) as archive:
        case = _csv(archive, "groups.csv")[0]["case_id"]
        assert _csv(archive, "groups.csv")[0]["group_condition"] == "configured"
        assert _csv(archive, f"groups/{case}/document_update_operations.csv") == []
        assert {
            row["event_id"]
            for row in _csv(archive, f"groups/{case}/event_sequence.csv")
        } == {row["event_id"] for row in events}
    participation = await collect(classroom, "participation")
    assert participation["groups"][0]["case_id"] == data["groups"][0]["case_id"]


async def test_research_export_joins_search_click_and_saved_source(store, classroom, tmp_path):
    context = {
        "project_id": classroom.project,
        "group_id": f"project:{classroom.project}",
        "user_id": classroom.student,
        "actor_type": "student",
        "event_domain": "rag",
        "stage_id": "meaning_exploration",
    }
    wiki_id = store.add(
        builder.WikiItem, project_id=classroom.project, created_by=classroom.student,
        updated_at=START, stage_id="meaning_exploration", item_type="evidence", title="Optics",
        content="Student notes", source_type="web", source_id="web:source", source_url="https://example.test/paper",
    )
    search_id = store.add(
        builder.ResearchEvent, **context, event_type="learner_web_search",
        event_time=START, payload={"query_length": 11, "result_count": 2, "query": "DO NOT EXPORT"},
    )
    reference = {"search_id": search_id, "source_id": "web:source", "result_rank": 1}
    store.add(
        builder.ResearchEvent, **context, event_type="learner_web_result_open",
        event_time=START + timedelta(seconds=1), payload=reference,
    )
    store.add(
        builder.ResearchEvent, **context, event_type="learner_web_result_save",
        event_time=START + timedelta(seconds=2), payload={**reference, "wiki_item_id": wiki_id},
    )
    data = await collect(classroom, "research", from_date=DAY, through_date=DAY)
    path = tmp_path / "search.zip"
    builder.write_teacher_export(
        str(path), classroom.course, data, profile="research", include_files=False
    )
    with zipfile.ZipFile(path) as archive:
        events_file = next(name for name in archive.namelist() if name.endswith("/event_sequence.csv"))
        knowledge_file = next(name for name in archive.namelist() if name.endswith("/knowledge.csv"))
        search, opened, saved = _csv(archive, events_file)
        card, = _csv(archive, knowledge_file)
        assert "DO NOT EXPORT" not in archive.read(events_file).decode("utf-8-sig")
        assert search["event_id"] == search["search_id"] == opened["search_id"] == saved["search_id"]
        assert opened["source_id"] == saved["source_id"] == card["source_id"]
        assert search["result_count"] == "2" and opened["result_rank"] == "1"
        assert saved["object_id"] == card["object_id"]
        assert card["source_url"] == "https://example.test/paper"


async def test_export_includes_public_group_ai_web_decisions_without_queries_or_private_tutor_data(
    store, classroom, tmp_path,
):
    context = {
        "project_id": classroom.project, "group_id": f"project:{classroom.project}",
        "room_id": f"project:{classroom.project}", "actor_type": "ai_assistant",
        "event_domain": "rag", "stage_id": "meaning_exploration",
    }
    for index, (event, status) in enumerate((
        ("retrieval_requested", "local_evidence"),
        ("retrieval_requested", "failed"),
        ("web_search_requested", "failed"),
    )):
        store.add(
            builder.ResearchEvent, **context, event_type=event,
            event_time=START + timedelta(seconds=index),
            payload={"web_fallback_status": status, "query_length": 12, "result_count": 0,
                     "query": "RAW QUERY", "error": "PROVIDER ERROR"},
        )
    for overrides, status in (
        ({"actor_type": "ai_tutor"}, "no_results"),
        ({"room_id": "private:assistant"}, "succeeded"),
        ({}, "invalid"),
    ):
        store.add(
            builder.ResearchEvent, **{**context, **overrides}, event_type="retrieval_requested",
            event_time=START, payload={"web_fallback_status": status},
        )
    data = await collect(classroom, "research", from_date=DAY, through_date=DAY)
    path = tmp_path / "ai-search.zip"
    builder.write_teacher_export(str(path), classroom.course, data, profile="research", include_files=False)
    with zipfile.ZipFile(path) as archive:
        csv_path = next(name for name in archive.namelist() if name.endswith("/event_sequence.csv"))
        events = _csv(archive, csv_path)
        assert [(row["event_type"], row["web_fallback_status"]) for row in events] == [
            ("retrieval_requested", "local_evidence"),
            ("retrieval_requested", "failed"),
            ("web_search_requested", "failed"),
        ]
        text = archive.read(csv_path).decode("utf-8-sig")
        assert "RAW QUERY" not in text and "PROVIDER ERROR" not in text
        assert all(row["query_length"] == "12" and row["result_count"] == "0" for row in events)


async def test_board_export_replays_confirmed_changes_and_keeps_observations_separate(store, classroom, tmp_path):
    scope = {"project_id": classroom.project}
    other_group = store.add(builder.Project, course_id=str(classroom.course.id), name="Other group")
    foreign_image = store.add(builder.Resource, project_id=other_group)
    own_image = store.add(builder.Resource, **scope)
    node = {
        "id": "claim", "type": "claim", "position": {"x": 5, "y": 6},
        "data": {"label": "Legacy title", "content": "Opening claim", "authorId": classroom.student,
                 "authorName": "SECRET DIRECT NAME", "sourceUrl": "https://example.test/paper?token=DO_NOT_EXPORT",
                 "imageUrl": f"/api/v1/storage/resources/{foreign_image}/view",
                 "extra": "SECRET EXTRA FIELD"},
    }
    argument = {
        "id": "evidence", "type": "evidence", "position": {"x": 20, "y": 30},
        "data": {"content": "Field notes", "sourceRef": "card-1", "authorId": classroom.idle,
                 "imageUrl": f"/api/v1/storage/resources/{own_image}/view"},
    }
    material = {"id": "card-1", "type": "text", "content": "Group material"}
    edge = {"id": "claim-edge", "source": "evidence", "target": "claim", "data": {"label": "supports"}}
    revised = {**node, "data": {**node["data"], "content": "Revised claim"}}
    context = {**scope, "created_by": classroom.student, "actor_type": "student", "experiment_version_id": "design-v2"}

    def save(version, timestamp, nodes, edges=(), cards=(), **kwargs):
        return store.add(
            builder.InquirySnapshot, **context, snapshot_type="inquiry", snapshot_version=version,
            created_at=timestamp, compressed=True,
            data=zlib.compress(json.dumps({"nodes": nodes, "edges": edges, "scrapbook": cards}).encode()),
            **kwargs,
        )

    def change(kind, action, before=None, after=None):
        return {"kind": kind, "action": action, "object_id": (after or before)["id"], "before": before, "after": after}

    opening = save(1, START - timedelta(seconds=1), [node], cards=[material])
    added = save(2, START, [node, argument], [edge], [material], stage_id="inquiry", committed_changes=[
        change("node", "create", after=argument), change("edge", "create", after=edge),
    ])
    save(3, START + timedelta(seconds=1), [revised, argument], [edge], [material],
         stage_id="argumentation", committed_changes=[change("node", "update", before=node, after=revised)])
    closing = save(4, START + timedelta(seconds=2), [revised], cards=[material], stage_id="argumentation", committed_changes=[
        change("node", "delete", before=argument), change("edge", "delete", before=edge),
    ])
    save(5, END, [], committed_changes=[change("node", "delete", before=revised)])
    store.add(builder.InquirySnapshot, project_id=other_group, created_at=START, snapshot_version=6,
              committed_changes=[change("node", "create", after={**node, "id": "foreign"})])
    for flags in ({}, {"visibility": "private"}):
        store.add(
            builder.ResearchEvent, **scope, actor_type="student", user_id=classroom.idle, stage_id="inquiry",
            event_time=START, event_domain="inquiry_structure", event_type="node_add",
            payload={"node_id": "evidence", "text": "DO NOT EXPORT PAYLOAD", **flags},
        )
    store.add(
        builder.WikiItem, **scope, created_by=classroom.student, updated_at=START, stage_id="inquiry",
        source_type="inquiry", source_id="evidence", item_type="evidence", title="Derived entry",
    )

    data = await collect(classroom, "research", from_date=DAY, through_date=DAY)
    path = tmp_path / "whiteboard.zip"
    builder.write_teacher_export(str(path), classroom.course, data, profile="research", include_files=False)
    with zipfile.ZipFile(path) as archive:
        case = _csv(archive, "groups.csv")[0]["case_id"]
        tables = {name: _csv(archive, f"groups/{case}/{name}.csv") for name in (
            "inquiry_checkpoints", "inquiry_objects", "inquiry_changes", "event_sequence", "inquiry_observations", "knowledge",
        )}
        assert json.loads(archive.read("manifest.json"))["schema_version"] == 4
        assert [row["revision_id"] for row in tables["inquiry_checkpoints"]] == [f"inquiry:{opening}", f"inquiry:{closing}"]
        changes = tables["inquiry_changes"]
        assert [(row["object_id"], row["action"]) for row in changes] == [
            ("inquiry_node:evidence", "create"), ("inquiry_edge:claim-edge", "create"),
            ("inquiry_node:claim", "update"), ("inquiry_node:evidence", "delete"), ("inquiry_edge:claim-edge", "delete"),
        ]
        assert [row["event_id"] for row in tables["event_sequence"]] == [row["event_id"] for row in changes]
        assert changes[1]["revision_id"] == f"inquiry:{added}"
        assert changes[1]["source_node_id"] == "inquiry_node:evidence"
        assert json.loads(changes[2]["changed_fields"]) == ["content"]
        assert json.loads(changes[3]["before_state"])["image_resource_id"] == f"resource:{own_image}"
        assert json.loads(changes[3]["before_state"])["source_object_id"] == "inquiry_material:card-1"
        assert changes[3]["after_state"] == ""
        assert tables["knowledge"][0]["source_id"] == "inquiry_node:evidence"
        assert [row["object_id"] for row in tables["inquiry_observations"]] == ["inquiry_node:evidence"]
        for name in archive.namelist():
            contents = archive.read(name).decode("utf-8-sig")
            assert not any(value in contents for value in (
                "DO_NOT_EXPORT", "DO NOT EXPORT PAYLOAD", "SECRET DIRECT NAME", "SECRET EXTRA FIELD",
                classroom.student, foreign_image, "inquiry_node:foreign",
            ))

    filtered = _tables(await collect(classroom, "research", from_date=DAY, through_date=DAY, stage_id="meaning_exploration"))
    assert filtered["inquiry_checkpoints"] == filtered["inquiry_objects"] == []
    assert {row["revision_id"] for row in filtered["inquiry_changes"]} == {f"inquiry:{added}"}
    assert all(row["stage_id"] == "meaning_exploration" for row in filtered["event_sequence"])
    # Only the two checkpoint queries need the blob; history uses a separate delta projection.
    blobs = [fields for model, _, fields in store.calls if model is builder.InquirySnapshot and "data" in fields]
    assert len(blobs) == 2


async def test_design_application_timeline_preserves_opening_and_excludes_prompts(store, classroom, tmp_path):
    teacher = classroom.course.teacher_id
    store.records[builder.Project][0]["experiment_version"].update({
        "learning_design": {"revision": "after-window", "roles": ["PRIVATE_DESIGN_PROMPT"]},
        "learning_design_applications": [
            {"revision": "past", "effective_at": START - timedelta(days=2), "source": "inherited", "actor_id": teacher},
            {"revision": "opening", "effective_at": START - timedelta(days=1), "source": "applied", "actor_id": teacher},
            {"revision": "in-window", "previous_revision": "opening", "effective_at": START,
             "source": "applied", "actor_id": teacher, "prompt": "PRIVATE_APPLICATION_FIELD"},
            {"revision": "after-window", "effective_at": END, "source": "applied", "actor_id": teacher},
        ],
    })
    data = await collect(classroom, "research", from_date=DAY, through_date=DAY, stage_id="meaning_exploration")
    path = tmp_path / "design.zip"
    builder.write_teacher_export(str(path), classroom.course, data, profile="research", include_files=False)
    with zipfile.ZipFile(path) as archive:
        group = _csv(archive, "groups.csv")[0]
        prefix = f"groups/{group['case_id']}"
        assert group["learning_design_revision"] == "after-window"
        assert group["learning_design_effective_at"].endswith("Z")
        rows = _csv(archive, f"{prefix}/learning_design_applications.csv")
        assert [(row["design_revision"], row["opening_context"].lower()) for row in rows] == [
            ("opening", "true"), ("in-window", "false"),
        ]
        assert rows[1]["previous_revision"] == "opening"
        assert rows[1]["actor_id"] != teacher
        assert _csv(archive, f"{prefix}/event_sequence.csv") == []
        for name in archive.namelist():
            assert b"PRIVATE_" not in archive.read(name)


async def test_unreadable_legacy_checkpoint_does_not_fail_research_export(store, classroom):
    store.add(builder.InquirySnapshot, project_id=classroom.project, data=b"not a valid board",
              created_at=START, snapshot_version=1, compressed=True)
    table = _tables(await collect(classroom, "research", from_date=DAY, through_date=DAY))
    assert [row["status"] for row in table["inquiry_checkpoints"]] == ["unreadable"]
    assert table["inquiry_objects"] == table["inquiry_changes"] == table["event_sequence"] == []


async def test_research_document_protocol_updates_are_public_metadata_only(
    store, classroom, tmp_path
):
    public = store.add(
        builder.Document, project_id=classroom.project, scope="shared", updated_at=END
    )
    personal = store.add(
        builder.Document,
        project_id=classroom.project,
        scope="personal",
        updated_at=START,
    )
    for doc, timestamp, kind in [
        (public, START, "update"),
        (public, START, "sync-step-2"),
        (public, END, "update"),
        (public, START, "awareness"),
        (personal, START, "update"),
    ]:
        store.add(
            "document_update_stream",
            document_id=doc,
            timestamp=timestamp,
            operation_type=kind,
            user_id=classroom.student,
            payload_size=24,
            update="secret raw bytes",
            client_id="private device",
        )
    data = await collect(classroom, "research", from_date=DAY, through_date=DAY)
    table = _tables(data)
    ops = table["document_update_operations"]
    assert [(row["object_id"], row["operation_type"]) for row in ops] == [
        (f"document:{public}", "update"),
        (f"document:{public}", "sync-step-2"),
    ]
    assert len({row["operation_id"] for row in ops}) == 2
    assert table["event_sequence"] == []
    assert len(table["stage_summary"]) == 4
    assert table["documents"][0]["object_id"] == ops[0]["object_id"]
    query, projection = next(
        (query, fields)
        for model, query, fields in store.calls
        if model == "document_update_stream"
    )
    assert query["document_id"] == {"$in": [public]}
    assert "update" not in projection and "client_id" not in projection
    path = tmp_path / "ops.zip"
    builder.write_teacher_export(
        str(path), classroom.course, data, profile="research", include_files=False
    )
    with zipfile.ZipFile(path) as archive:
        case = data["groups"][0]["case_id"]
        assert len(_csv(archive, f"groups/{case}/document_update_operations.csv")) == 2
        assert (
            "not text, keystrokes, or semantic"
            in json.loads(archive.read("manifest.json"))["document_update_operations"]
        )


async def test_artifact_links_and_missing_originals_without_partial_entries(
    store, classroom, tmp_path, monkeypatch
):
    from app.services.storage_service import storage_service

    scope = {"project_id": classroom.project}
    doc = store.add(
        builder.Document,
        **scope,
        scope="shared",
        content="<p>Shared HTML</p>",
        title="Shared",
        updated_at=START,
    )
    private = store.add(
        builder.Document,
        **scope,
        scope="personal",
        content="personal data",
        updated_at=START,
    )
    store.add(
        builder.DocumentVersion,
        document_id=doc,
        created_at=START,
        version_number=4,
        content_state=b"not exported",
    )
    snapshot = store.add(
        builder.InquirySnapshot, **scope, created_at=START, data=b"not exported"
    )
    task = store.add(
        builder.Task,
        **scope,
        source_type="course_task_release",
        submission_status="submitted",
        title="Task",
        submitted_at=START,
        artifact_document_ids=[doc, private],
        artifact_inquiry_snapshot_id=snapshot,
        review_comment="private review",
    )
    older_task = store.add(
        builder.Task,
        **scope,
        source_type="course_task_release",
        submission_status="submitted",
        title="Previous title",
        submitted_at=START - timedelta(days=1),
        submission_note="previous note",
    )
    key_base = f"projects/{classroom.project}/task-artifacts"
    for parent, filename in [(task, "../../good.pdf"), (older_task, "unavailable.pdf")]:
        artifact = store.add(
            builder.TaskSubmissionArtifact,
            **scope,
            task_id=parent,
            filename=filename,
            size=4,
            file_key=f"{key_base}/{parent}/original",
            uploaded_at=START,
        )
        task_row = next(
            row for row in store.records[builder.Task] if str(row["_id"]) == parent
        )
        task_row["submission_artifact_ids"] = [artifact]
    store.add(
        builder.TaskSubmissionArtifact,
        **scope,
        task_id=task,
        filename="unlinked.pdf",
        size=4,
        uploaded_at=START,
    )
    store.add(
        builder.Resource,
        **scope,
        source_type="chat_attachment",
        filename="private tutor origin",
        uploaded_at=START,
    )
    store.add(
        builder.Resource,
        **scope,
        source_type="library",
        filename="malformed.pdf",
        uploaded_at=START,
        size=4,
        file_key=f"projects/{ObjectId()}/files/secret",
    )

    def write_file(key, target):
        if key == f"{key_base}/{task}/original":
            return target.write(b"good")
        assert key == f"{key_base}/{older_task}/original"
        target.write(b"part")
        raise OSError("provider endpoint and credential")

    monkeypatch.setattr(storage_service, "write_file_to", write_file)
    data = await collect(classroom, "artifacts", from_date=DAY, through_date=DAY)
    assert all(
        value not in str(data)
        for value in (
            private,
            "private review",
            "unlinked.pdf",
            "private tutor origin",
            "previous note",
        )
    )
    path = tmp_path / "artifacts.zip"
    assert (
        builder.write_teacher_export(
            str(path), classroom.course, data, profile="artifacts", include_files=True
        )
        == 2
    )
    with zipfile.ZipFile(path) as archive:
        case = data["groups"][0]["case_id"]
        folder = f"groups/{case}"
        files = _csv(archive, f"{folder}/submission_files.csv")
        original = next(
            row["archive_path"] for row in files if row["filename"].endswith("good.pdf")
        )
        assert archive.read(original) == b"good"
        assert ".." not in original.split("/")
        assert len([name for name in archive.namelist() if "/originals/" in name]) == 1
        errors = _csv(archive, "file_errors.csv")
        assert {row["filename"] for row in errors} == {
            "unavailable.pdf",
            "malformed.pdf",
        }
        assert all(row["reason"] == "unavailable" for row in errors)
        assert b"credential" not in archive.read("file_errors.csv")
        submissions = {
            row["object_id"]: row for row in _csv(archive, f"{folder}/submissions.csv")
        }
        assert submissions[f"task:{older_task}"]["reference_only"] == "True"
        assert {f"document:{doc}", f"inquiry:{snapshot}"} <= set(
            json.loads(submissions[f"task:{task}"]["linked_object_ids"])
        )
        document = _csv(archive, f"{folder}/documents.csv")[0]
        assert (document["text"], document["html"]) == (
            "Shared HTML",
            "<p>Shared HTML</p>",
        )
        assert (
            _csv(archive, f"{folder}/document_versions.csv")[0]["document_id"]
            == document["object_id"]
        )
        assert json.loads(archive.read("manifest.json"))["missing_files"] == 2


@pytest.mark.parametrize(
    "value",
    [
        "=1+2",
        "+cmd",
        "-1",
        "@cmd",
        "\tplain",
        "\rplain",
        "\n=1",
        "   =1",
        "'literal",
        "\uff1dcmd",
    ],
)
def test_formula_guard_round_trips(value):
    assert builder._csv_cell(value) == "'" + value
    assert builder._csv_cell("case-22fd") == "case-22fd"
    assert builder._csv_cell(-1) == -1
