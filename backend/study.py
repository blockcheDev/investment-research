"""研究簿的时点资料、事前预测和规则试用。调用方持有手记事务。"""

from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import re
import secrets

from journal import portfolio, research
from journal.store import Invalid, event, text


READS = {"map", "timeline", "brief", "trials", "review", "performance"}
WRITES = {"link", "evidence", "view", "trial", "sample", "rethink", "assess"}
SOURCES = ("person", "model", "research")


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS study_trials (
        id TEXT PRIMARY KEY, rule_id TEXT NOT NULL, version INTEGER NOT NULL,
        body TEXT NOT NULL, UNIQUE(rule_id, version),
        FOREIGN KEY(rule_id, version) REFERENCES research_versions(item, version)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS study_notes (
        seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, topic_id TEXT NOT NULL,
        version INTEGER NOT NULL, kind TEXT NOT NULL, recorded_at TEXT NOT NULL,
        trial_id TEXT REFERENCES study_trials(id), body TEXT NOT NULL,
        FOREIGN KEY(topic_id, version) REFERENCES research_versions(item, version)
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS study_topic ON study_notes(topic_id, seq)")
    db.execute("CREATE INDEX IF NOT EXISTS study_forecasts ON study_notes(trial_id)")
    # 多次写入可能使用同一时钟值。首次手记落库时记下当时能看到的最后一行。
    db.execute("""CREATE TABLE IF NOT EXISTS study_cutoffs (
        event_seq INTEGER PRIMARY KEY REFERENCES events(seq) ON DELETE CASCADE,
        note_seq INTEGER NOT NULL, market_id INTEGER NOT NULL
    )""")
    latest = "(SELECT COALESCE(MAX(id),0) FROM market_rows)" if _exists(db, "market_rows") else "0"
    db.execute(f"""CREATE TRIGGER IF NOT EXISTS study_mark_choice AFTER INSERT ON events
        WHEN EXISTS (SELECT 1 FROM study_trials)
        AND NOT EXISTS (SELECT 1 FROM events WHERE entry=NEW.entry AND seq<NEW.seq)
        BEGIN INSERT INTO study_cutoffs(event_seq,note_seq,market_id)
        VALUES(NEW.seq, (SELECT COALESCE(MAX(seq),0) FROM study_notes), {latest}); END""")
    db.execute("""CREATE TABLE IF NOT EXISTS study_samples (
        id TEXT PRIMARY KEY, trial_id TEXT NOT NULL REFERENCES study_trials(id),
        entry_id TEXT NOT NULL, start_at TEXT NOT NULL, due_at TEXT NOT NULL,
        body TEXT NOT NULL, rethink TEXT, assessment TEXT, UNIQUE(trial_id, entry_id)
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS study_entry ON study_samples(entry_id)")
    db.execute("""CREATE TABLE IF NOT EXISTS study_predictions (
        view_id TEXT PRIMARY KEY REFERENCES study_notes(id),
        sample_id TEXT NOT NULL REFERENCES study_samples(id)
    )""")
    # 一条手记的多个事件共用 entry，不能作为 SQLite 外键的唯一目标。
    db.execute("""CREATE TRIGGER IF NOT EXISTS study_keep_entry BEFORE DELETE ON events
        WHEN EXISTS (SELECT 1 FROM study_samples WHERE entry_id = OLD.entry)
        BEGIN SELECT RAISE(ABORT, '已有试用样本引用这笔手记。'); END""")


def _fields(data, *allowed):
    if not isinstance(data, dict) or data.keys() - set(allowed):
        raise Invalid("请检查研究操作和字段。")


def _id(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{32}", value):
        raise Invalid("请重新选择要引用的记录。")
    return value


def _word(data, key, required=True, limit=4000):
    value = text(data, key, required=required, limit=limit)
    if re.search(r"[\ud800-\udfff]", value):
        raise Invalid("请检查文字编码。")
    return value


def _option(data, key, options):
    if data.get(key) not in options:
        raise Invalid("请核对选项。")
    return data[key]


def _instant(value, now):
    return portfolio._instant(value, now, "资料时点")


def _json(value):
    return json.dumps(value, ensure_ascii=False)


def _exists(db, table):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()


def _versions(db, key, at):
    rows = db.execute("SELECT body FROM research_versions WHERE item=? ORDER BY version", (key,))
    versions = (json.loads(raw) for raw, in rows)
    return [v for v in versions if datetime.fromisoformat(v["recorded_at"]) <= at]


def _notes(db, at, topic_id=None, max_seq=None, kind=None):
    sql, params = "SELECT body FROM study_notes WHERE recorded_at <= ?", [at.isoformat()]
    if topic_id is not None:
        sql += " AND topic_id=?"
        params.append(topic_id)
    if max_seq is not None:
        sql += " AND seq <= ?"
        params.append(max_seq)
    if kind:
        sql += " AND kind=?"
        params.append(kind)
    return [json.loads(row[0]) for row in db.execute(sql + " ORDER BY seq", params)]


def _links(notes):
    current = {}
    for note in notes:
        if note["kind"] == "link":
            current[note["topic_id"], note["asset_id"]] = note
    return [n for n in current.values() if n["linked"]]


def _evidence(notes):
    current = {}
    for note in notes:
        if note["kind"] == "evidence":
            current.pop(note.get("supersedes"), None)
            current[note["id"]] = note
    return list(current.values())


def _note(db, action, data, now):
    key, version = _id(data.get("topic_id")), data.get("version")
    topic, = research.bind(db, [{"kind": "topic", "id": key, "version": version}])
    _instant(topic["recorded_at"], now)
    notes = _notes(db, now, key, kind="link" if action == "link" else "evidence")
    base = ("topic_id", "version")
    note = dict(id=secrets.token_hex(16), kind=action, topic_id=key, version=version,
                recorded_at=now.isoformat())
    if action == "link":
        _fields(data, *base, "linked", "asset_id")
        asset_id, linked = _id(data.get("asset_id")), data.get("linked")
        previous = next((link for link in _links(notes) if link["asset_id"] == asset_id), None)
        if type(linked) is not bool or linked == bool(previous):
            raise Invalid("请检查标的与主题的当前关联状态。")
        # 已过期或已移出标的库的历史关联仍可解除。
        asset = portfolio.bind(db, [asset_id], now)[0] if linked else previous["asset"]
        note.update(asset_id=asset_id, asset=asset, linked=linked)
    elif action == "evidence":
        _fields(data, *base, "stance", "source", "body", "available_at", "as_of", "supersedes")
        available = _instant(data.get("available_at"), now)
        note.update(stance=_option(data, "stance", ("support", "counter", "neutral")),
                    source=_word(data, "source", limit=300), body=_word(data, "body"),
                    available_at=available.isoformat())
        if "as_of" in data:
            note["as_of"] = _instant(data["as_of"], available).isoformat()
        if "supersedes" in data:
            previous = _id(data["supersedes"])
            if previous not in {v["id"] for v in _evidence(notes)}:
                raise Invalid("只能更正本主题尚未被取代的证据。")
            note["supersedes"] = previous
    else:
        lenses = ("industry", "fit", "valuation", "risk")
        _fields(data, *base, "viewpoint", "judgment", "invalidation", "trial_id", "prediction", *lenses)
        note.update(viewpoint=_option(data, "viewpoint", SOURCES), judgment=_word(data, "judgment"),
                    invalidation=_word(data, "invalidation"), evidence_ids=[n["id"] for n in _evidence(notes)])
        note.update({k: _word(data, k) for k in lenses if k in data})
        if "trial_id" in data or "prediction" in data:
            trial = _get_trial(db, data.get("trial_id"), now, require_open=True)
            note.update(trial_id=trial["id"], prediction=_option(data, "prediction", ("met", "missed", "uncertain")))
    db.execute("""INSERT INTO study_notes(id, topic_id, version, kind, recorded_at, trial_id, body)
                  VALUES(?, ?, ?, ?, ?, ?, ?)""",
               (note["id"], key, version, action, note["recorded_at"], note.get("trial_id"), _json(note)))
    return note


def _market(db, asset_id, at, max_id=None):
    if not _exists(db, "market_rows"):
        return None
    from . import market
    return {kind: market.latest(db, asset_id, kind, at, recorded=True, max_id=max_id)
            for kind in ("quote", "report", "valuation", "holdings")}


def _read_topic(db, action, data, now):
    at = _instant(data["as_of"], now) if "as_of" in data else now
    if action == "map":
        _fields(data, "as_of", "topic_id", "asset_id")
        topic = _id(data["topic_id"]) if "topic_id" in data else None
        asset = _id(data["asset_id"]) if "asset_id" in data else None
        links = _links(_notes(db, at, topic, kind="link"))
        return {"as_of": at.isoformat(), "links": [v for v in links if not asset or v["asset_id"] == asset]}
    if action == "timeline":
        _fields(data, "as_of", "topic_id")
        key = _id(data.get("topic_id"))
        versions = _versions(db, key, at)
        if not versions or versions[-1]["kind"] != "topic":
            raise Invalid("该时点没有可见的研究主题。")
        notes = _notes(db, at, key)
        return {"as_of": at.isoformat(), "versions": versions,
                "links": [n for n in notes if n["kind"] == "link"],
                "evidence": [n for n in notes if n["kind"] == "evidence"],
                "views": [n for n in notes if n["kind"] == "view"]}

    # 只取标的、研究问题与当时可见的事实。账户、成交、盈亏和旧判断均不参与。
    _fields(data, "asset_id", "as_of")
    asset_id = _id(data.get("asset_id"))
    asset, = portfolio.bind(db, [asset_id], at)
    topics = []
    for link in _links(_notes(db, at, kind="link")):
        if link["asset_id"] != asset_id:
            continue
        key = link["topic_id"]
        topic = _versions(db, key, at)[-1]
        item = {k: topic[k] for k in ("id", "version", "title", "check_date", "invalidation")}
        item["evidence"] = _evidence(_notes(db, at, key, kind="evidence"))
        topics.append(item)
    return {"as_of": at.isoformat(), "asset": asset, "topics": topics,
            "market": _market(db, asset_id, at), "questions": ["行业逻辑", "标的匹配度", "估值", "当前风险"]}


def _trial(db, data, now):
    _fields(data, "rule_id", "version", "horizon_days", "benchmark", "criterion", "scope", "origin_sample_id")
    rule_id, version, days = _id(data.get("rule_id")), data.get("version"), data.get("horizon_days")
    if type(days) is not int or not 1 <= days <= 3650:
        raise Invalid("观察期须为 1 到 3650 整天。")
    versions = _versions(db, rule_id, now)
    if (type(version) is not int or not versions or versions[-1]["version"] != version
            or versions[-1]["action"] != "propose"):
        raise Invalid("请从最新的待启用规则提案开始试用。")
    if db.execute("SELECT 1 FROM study_trials WHERE rule_id=? AND version=?", (rule_id, version)).fetchone():
        raise Invalid("该提案已经登记试用。修改条件时请另提一版。")
    trial = dict(id=secrets.token_hex(16), rule_id=rule_id, version=version, horizon_days=days,
                 benchmark=_word(data, "benchmark"), criterion=_word(data, "criterion"),
                 scope=_word(data, "scope", False), recorded_at=now.isoformat())
    if "origin_sample_id" in data:
        origin = _get_sample(db, data["origin_sample_id"])
        if not origin["assessment"]:
            raise Invalid("来源复盘尚未完成。")
        _instant(origin["assessment"]["recorded_at"], now)
        trial["origin_sample_id"] = origin["id"]
    db.execute("INSERT INTO study_trials(id,rule_id,version,body) VALUES (?,?,?,?)",
               (trial["id"], rule_id, version, _json(trial)))
    return trial


def _get_trial(db, key, at, *, require_open=False):
    row = db.execute("SELECT body FROM study_trials WHERE id=?", (_id(key),)).fetchone()
    if not row:
        raise Invalid("请重新选择试用计划。")
    plan = json.loads(row[0])
    _instant(plan["recorded_at"], at)
    if require_open and _versions(db, plan["rule_id"], at)[-1]["version"] != plan["version"]:
        raise Invalid("提案已改版或已结束试用。已登记的样本仍按原条件复盘。")
    return plan


def _trials(db, data, now):
    _fields(data, "rule_id")
    rule_id = _id(data["rule_id"]) if "rule_id" in data else None
    result = []
    for body, in db.execute("SELECT body FROM study_trials ORDER BY rowid DESC"):
        trial = json.loads(body)
        if datetime.fromisoformat(trial["recorded_at"]) > now or (rule_id and trial["rule_id"] != rule_id):
            continue
        versions = _versions(db, trial["rule_id"], now)
        trial["open"] = versions[-1]["version"] == trial["version"]
        rows = db.execute("""SELECT id,entry_id,due_at,rethink IS NOT NULL,assessment IS NOT NULL
                             FROM study_samples WHERE trial_id=? ORDER BY start_at""", (trial["id"],))
        trial["samples"] = [dict(id=key, entry_id=entry, due_at=due, rethought=bool(step), done=bool(done))
                            for key, entry, due, step, done in rows]
        result.append(trial)
    return {"trials": result}


def _get_sample(db, key):
    row = db.execute("SELECT body,rethink,assessment FROM study_samples WHERE id=?", (_id(key),)).fetchone()
    if not row:
        raise Invalid("请重新选择试用样本。")
    body, rethink, assessment = row
    return dict(json.loads(body), rethink=rethink and json.loads(rethink),
                assessment=assessment and json.loads(assessment))


def _events(db, entry):
    rows = db.execute("SELECT seq,body FROM events WHERE entry=? ORDER BY seq", (entry,))
    return [(seq, json.loads(body)) for seq, body in rows]


def _cutoffs(db, seq):
    row = db.execute("SELECT note_seq,market_id FROM study_cutoffs WHERE event_seq=?", (seq,)).fetchone()
    if not row:
        raise Invalid("这笔决定缺少当时的资料范围，请选择试用登记后的新决定。")
    return row


def _sample(db, data, now):
    _fields(data, "trial_id", "entry_id", "views")
    trial = _get_trial(db, data.get("trial_id"), now, require_open=True)
    entry_id, ids = _id(data.get("entry_id")), data.get("views")
    if (not isinstance(ids, list) or not 1 <= len(ids) <= len(SOURCES)
            or len({_id(key) for key in ids}) != len(ids)):
        raise Invalid("请选取同一研究主题下事前登记的判断，每个来源最多一次。")
    events = _events(db, entry_id)
    if len(events) != 1 or events[0][1]["kind"] != "choice":
        raise Invalid("请在首次决定后、更正与复盘前登记样本。")
    seq, choice = events[0]
    start = _instant(choice["occurred_at"], now)
    if choice["stage"] == "thought" or choice["occurred_at"] != choice["recorded_at"]:
        raise Invalid("想法或事后补记不能用作事前样本。")
    _instant(trial["recorded_at"], start)
    try:
        due = start + timedelta(days=trial["horizon_days"])
    except OverflowError:
        raise Invalid("观察期超出可用范围。") from None
    if due <= now:
        raise Invalid("观察期已经结束，不能补登记样本。")
    if db.execute("SELECT 1 FROM study_samples WHERE trial_id=? AND entry_id=?",
                  (trial["id"], entry_id)).fetchone():
        raise Invalid("同一试用中的一次决定只能登记一个样本。")

    row = db.execute("SELECT topic_id FROM study_notes WHERE id=? AND kind='view'", (ids[0],)).fetchone()
    topic = next((v for v in choice.get("research", []) if row and v["id"] == row[0]), None)
    if not topic:
        raise Invalid("事前判断需对应首次手记明确引用的主题版本。")
    note_seq, _ = _cutoffs(db, seq)
    notes = _notes(db, start, topic["id"], max_seq=note_seq)
    latest = {}
    for view in notes:
        if view.get("trial_id") == trial["id"] and view["version"] == topic["version"]:
            latest[view["viewpoint"]] = view
    # 同一次选择收齐所有来源的末次预测，缺席与弃权分别保留。已用预测不能再计一次。
    eligible = {v["id"] for v in latest.values() if not db.execute(
        "SELECT 1 FROM study_predictions WHERE view_id=?", (v["id"],)).fetchone()}
    if eligible != set(ids):
        raise Invalid("请核对该试用在决定前各来源最新、尚未使用的全部预测。")
    linked = {link["asset_id"] for link in _links(notes)}
    assets = {a["id"] for a in choice.get("instruments", [])}
    verified = bool(assets) and not choice["assets"] and assets <= linked
    evidence_ids = [n["id"] for n in _evidence(notes)]
    same_evidence = all(v["evidence_ids"] == evidence_ids for v in latest.values() if v["id"] in eligible)
    sample = dict(id=secrets.token_hex(16), trial_id=trial["id"], entry_id=entry_id, topic_id=topic["id"],
                  version=topic["version"], recorded_at=now.isoformat(), start_at=start.isoformat(),
                  due_at=due.isoformat(), views=ids, linked=verified, same_evidence=same_evidence)
    db.execute("""INSERT INTO study_samples(id,trial_id,entry_id,start_at,due_at,body)
                  VALUES (?,?,?,?,?,?)""", (sample["id"], trial["id"], entry_id, sample["start_at"],
                                            sample["due_at"], _json(sample)))
    db.executemany("INSERT INTO study_predictions(view_id,sample_id) VALUES (?,?)",
                   [(key, sample["id"]) for key in ids])
    return sample


def _review(db, data, now):
    _fields(data, "sample_id")
    sample = _get_sample(db, data.get("sample_id"))
    events = _events(db, sample["entry_id"])
    seq, choice = events[0]
    start = _instant(sample["start_at"], now)
    note_seq, market_id = _cutoffs(db, seq)
    notes = _notes(db, start, sample["topic_id"], max_seq=note_seq)
    materials = {key: choice[key] for key in ("occurred_at", "assets", "instruments", "materials",
                                             "alternatives", "research") if key in choice}
    materials["evidence"] = _evidence(notes)
    trial = materials["trial"] = _get_trial(db, sample["trial_id"], start)
    rule, = db.execute("SELECT body FROM research_versions WHERE item=? AND version=?",
                       (trial["rule_id"], trial["version"])).fetchone()
    materials["proposal"] = json.loads(rule)
    materials["market"] = {a["id"]: _market(db, a["id"], start, market_id) for a in choice.get("instruments", [])}
    result = dict(sample_id=sample["id"], phase="blind", due_at=sample["due_at"], materials=materials)
    if not sample["rethink"]:
        return result
    result.update(phase="execution", rethink=sample["rethink"], choice=choice,
                  corrections=[v for _, v in events if v["kind"] == "correction"],
                  views=[n for n in notes if n["id"] in sample["views"]], execution=None)
    if _exists(db, "execution_orders"):
        from . import execution
        result["execution"] = execution.by_decision(db, sample["entry_id"])
    if sample["assessment"]:
        outcome = sample["assessment"]
        result.update(phase="complete", assessment=outcome, review=dict(events)[outcome["event_seq"]])
    return result


def _finish(db, action, data, now):
    sample = _get_sample(db, data.get("sample_id"))
    if now < datetime.fromisoformat(sample["due_at"]) or sample["assessment"]:
        raise Invalid("请在观察期满后复盘，已完成的样本不可覆盖。")
    if action == "rethink":
        _fields(data, "sample_id", "awareness", "rethink")
        if sample["rethink"]:
            raise Invalid("已保存本次重新判断。")
        result = dict(awareness=_option(data, "awareness", ("known", "unknown", "unsure")),
                      rethink=_word(data, "rethink"), recorded_at=now.isoformat())
        db.execute("UPDATE study_samples SET rethink=? WHERE id=?", (_json(result), sample["id"]))
        return {"sample_id": sample["id"], "phase": "execution"}

    _fields(data, "sample_id", "execution", "conclusion", "result", "adherence", "basis")
    if not sample["rethink"]:
        raise Invalid("请先记录知情状态与重新判断。")
    _instant(sample["rethink"]["recorded_at"], now)
    assessment = dict(recorded_at=now.isoformat(), result=_option(data, "result", ("met", "missed", "unknown")),
                      basis=_word(data, "basis", False),
                      adherence=_option(data, "adherence", ("followed", "deviated", "unknown"))
                      if "adherence" in data else "unknown")
    # 同一事务追加标准手记复盘，保留此前单独设置的复查安排。
    previous = _events(db, sample["entry_id"])[-1][1]
    review = event("review", dict(awareness=sample["rethink"]["awareness"], rethink=sample["rethink"]["rethink"],
                                  execution=_word(data, "execution", False), conclusion=_word(data, "conclusion"),
                                  check_date=previous["check_date"], next_check=previous["next_check"]), now=now)
    cursor = db.execute("INSERT INTO events(entry,body) VALUES (?,?)", (sample["entry_id"], _json(review)))
    assessment["event_seq"] = cursor.lastrowid
    assessment["execution_recorded"] = bool(review["execution"])
    db.execute("UPDATE study_samples SET assessment=? WHERE id=?", (_json(assessment), sample["id"]))
    return {"sample_id": sample["id"], "phase": "complete", "assessment": assessment}


def _performance(db, data, now):
    _fields(data, "trial_id")
    trial = _get_trial(db, data.get("trial_id"), now)
    rows = db.execute("""SELECT body,rethink,assessment FROM study_samples
                         WHERE trial_id=? ORDER BY start_at,id""", (trial["id"],))
    samples = [(json.loads(raw), step and json.loads(step), end and json.loads(end)) for raw, step, end in rows]
    forecasts = {}
    unbound = Counter()
    for raw, sample_id in db.execute("""SELECT n.body,p.sample_id FROM study_notes n
        LEFT JOIN study_predictions p ON n.id=p.view_id WHERE n.trial_id=?""", (trial["id"],)):
        view = json.loads(raw)
        if sample_id:
            forecasts.setdefault(sample_id, {})[view["viewpoint"]] = view["prediction"]
        else:
            unbound[view["viewpoint"]] += 1

    # 同一试用锁定了相同窗长。相邻区间相交时两侧均排除，连锁重叠也全部标出。
    overlaps = set()
    for (a, _, _), (b, _, _) in zip(samples, samples[1:]):
        if a["due_at"] >= b["start_at"]:
            overlaps.update((a["id"], b["id"]))
    sources = {v: dict(unbound=unbound[v], absent=0, uncertain=0, directional=0,
                       agree=0, disagree=0, paired_agree=0, paired_disagree=0) for v in SOURCES}
    process, adherence, results, exclusions = Counter(), Counter(), Counter(), Counter()
    eligible = paired = overdue = 0
    for sample, step, end in samples:
        key = sample["id"]
        process[step["awareness"] if step else "pending"] += 1
        adherence[end["adherence"] if end else "pending"] += 1
        results[end["result"] if end else "pending"] += 1
        if not end and sample["due_at"] <= now.isoformat():
            overdue += 1
        flags = {"overlap": key in overlaps, "unlinked": not sample["linked"], "pending": not end,
                 "evidence_changed": not sample["same_evidence"],
                 "aware_or_unsure": step and step["awareness"] != "unknown",
                 "execution": end and (end["adherence"] != "followed" or not end["execution_recorded"]),
                 "outcome": end and (end["result"] == "unknown" or not end["basis"])}
        excluded = [reason for reason, present in flags.items() if present]
        exclusions.update(excluded)
        directions = forecasts[key]
        common = all(directions.get(v) in ("met", "missed") for v in SOURCES)
        if not excluded:
            eligible += 1
            paired += int(common)
        for viewpoint, counts in sources.items():
            prediction = directions.get(viewpoint, "absent")
            if prediction in ("absent", "uncertain"):
                counts[prediction] += 1
                continue
            counts["directional"] += 1
            if not excluded:
                match = "agree" if prediction == end["result"] else "disagree"
                counts[match] += 1
                if common:
                    counts["paired_" + match] += 1
    return dict(trial=trial, registered=len(samples), completed=len(samples) - results["pending"],
                overdue=overdue, process=dict(process), adherence=dict(adherence), results=dict(results),
                eligible=eligible, paired=paired, exclusions=dict(exclusions), sources=sources,
                caution="仅列本次试用的人工核对次数。跨来源只看共同样本，排除原因可重叠。"
                        "小样本、选择性登记和行情关联会影响结果，不能据此排名或推断因果。")


def handle(db, action, data, now):
    if not isinstance(data, dict) or not isinstance(action, str):
        raise Invalid("请检查研究操作和参数。")
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise Invalid("研究记录需要含时区的当前时间。")
    now = now.astimezone(timezone.utc)
    if action in ("link", "evidence", "view"):
        return _note(db, action, data, now)
    if action in ("map", "timeline", "brief"):
        return _read_topic(db, action, data, now)
    if action in ("rethink", "assess"):
        return _finish(db, action, data, now)
    handler = {"trial": _trial, "trials": _trials, "sample": _sample,
               "review": _review, "performance": _performance}.get(action)
    if handler is None:
        raise Invalid("未知研究操作。")
    return handler(db, data, now)
