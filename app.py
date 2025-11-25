from flask import (
    Flask,
    render_template,
    request,
    redirect,
    url_for,
    session,
    Response,
)
from datetime import datetime
import sqlite3
from pathlib import Path
from functools import wraps
import csv
import io

import os
from flask import (
    Flask,
    render_template,
    request,
    redirect,
    url_for,
    session,
    Response,
)
# ↑ ここに os の import を足すのをお忘れなく

import os
from flask import Flask, render_template, request, redirect, url_for, session, Response
# ↑ os をインポートしていることを確認

app = Flask(__name__)

# 環境変数 SECRET_KEY があればそれを使う（なければ開発用の値）
app.secret_key = os.environ.get("SECRET_KEY", "dev-secret-key")


DB_PATH = Path("polls.db")

# 管理者用の簡易ユーザー情報（本番では環境変数などで管理推奨）
ADMIN_USERNAME = "admin"
ADMIN_PASSWORD = "password123"


# ====== DB ヘルパー ======

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
    cur = conn.cursor()

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS polls (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            question TEXT NOT NULL,
            end_time TEXT,
            allow_multi INTEGER NOT NULL,
            anonymous INTEGER NOT NULL,
            allow_add_choice INTEGER NOT NULL,
            hide_results_until_end INTEGER NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS choices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            poll_id INTEGER NOT NULL,
            text TEXT NOT NULL,
            vote_count INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (poll_id) REFERENCES polls(id) ON DELETE CASCADE
        )
        """
    )

    conn.commit()
    conn.close()


def row_to_poll(row, choices_rows):
    if row is None:
        return None

    end_time_str = row["end_time"]
    end_time = datetime.fromisoformat(end_time_str) if end_time_str else None
    choices = [r["text"] for r in choices_rows]
    votes = {r["text"]: r["vote_count"] for r in choices_rows}

    return {
        "id": row["id"],
        "question": row["question"],
        "choices": choices,
        "votes": votes,
        "end_time": end_time,
        "allow_multi": bool(row["allow_multi"]),
        "anonymous": bool(row["anonymous"]),
        "allow_add_choice": bool(row["allow_add_choice"]),
        "hide_results_until_end": bool(row["hide_results_until_end"]),
        "created_at": datetime.fromisoformat(row["created_at"]),
    }


def fetch_poll(poll_id: int):
    conn = get_db()
    cur = conn.cursor()

    cur.execute("SELECT * FROM polls WHERE id = ?", (poll_id,))
    poll_row = cur.fetchone()
    if poll_row is None:
        conn.close()
        return None

    cur.execute("SELECT * FROM choices WHERE poll_id = ? ORDER BY id", (poll_id,))
    choices = cur.fetchall()
    conn.close()

    return row_to_poll(poll_row, choices)


def is_poll_ended(poll):
    if poll["end_time"] is None:
        return False
    return datetime.now() >= poll["end_time"]


# ====== 管理ログイン用デコレータ ======

def admin_login_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not session.get("admin_logged_in"):
            # ログイン後に戻るためのURLを渡す
            return redirect(url_for("admin_login", next=request.path))
        return f(*args, **kwargs)

    return wrapper


# ====== ルーティング ======

@app.route("/")
def home():
    return redirect(url_for("create_poll"))


@app.route("/create", methods=["GET", "POST"])
def create_poll():
    if request.method == "POST":
        question = request.form.get("question", "").strip()
        raw_choices = request.form.getlist("choices")
        choices = [c.strip() for c in raw_choices if c.strip()]

        # 終了日時
        has_end_time = "has_end_time" in request.form
        end_time = None
        dt_str = ""
        if has_end_time:
            dt_str = request.form.get("end_time", "").strip()
            if dt_str:
                try:
                    end_time = datetime.strptime(dt_str, "%Y-%m-%dT%H:%M")
                except ValueError:
                    end_time = None

        allow_multi = "allow_multi" in request.form
        anonymous = "anonymous" in request.form
        allow_add_choice = "allow_add_choice" in request.form
        hide_results_until_end = "hide_results_until_end" in request.form

        if not question or len(choices) < 2:
            error = "質問内容と2つ以上の選択肢を入力してください。"
            return render_template(
                "create_poll.html",
                error=error,
                question=question,
                choices=choices,
                has_end_time=has_end_time,
                end_time_str=dt_str if has_end_time else "",
                allow_multi=allow_multi,
                anonymous=anonymous,
                allow_add_choice=allow_add_choice,
                hide_results_until_end=hide_results_until_end,
            )

        conn = get_db()
        cur = conn.cursor()

        cur.execute(
            """
            INSERT INTO polls (
                question, end_time, allow_multi, anonymous,
                allow_add_choice, hide_results_until_end, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                question,
                end_time.isoformat() if end_time else None,
                int(allow_multi),
                int(anonymous),
                int(allow_add_choice),
                int(hide_results_until_end),
                datetime.now().isoformat(),
            ),
        )
        poll_id = cur.lastrowid

        for c in choices:
            cur.execute(
                "INSERT INTO choices (poll_id, text, vote_count) VALUES (?, ?, 0)",
                (poll_id, c),
            )

        conn.commit()
        conn.close()

        return redirect(url_for("vote", poll_id=poll_id))

    return render_template("create_poll.html")


@app.route("/polls")
def list_polls():
    """投票一覧（公開用） - sort=latest | status"""
    sort_mode = request.args.get("sort", "latest")

    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT
            p.*,
            COALESCE(SUM(c.vote_count), 0) AS total_votes
        FROM polls p
        LEFT JOIN choices c ON p.id = c.poll_id
        GROUP BY p.id
        """
    )
    rows = cur.fetchall()
    conn.close()

    poll_list = []
    now = datetime.now()
    for r in rows:
        end_time = (
            datetime.fromisoformat(r["end_time"]) if r["end_time"] else None
        )
        ended = end_time is not None and now >= end_time
        poll_list.append(
            {
                "id": r["id"],
                "question": r["question"],
                "ended": ended,
                "total": r["total_votes"],
                "created_at": r["created_at"],
                "end_time": r["end_time"],
            }
        )

    if sort_mode == "status":
        # 受付中 → 終了 の順、同じ中では新しい順
        poll_list.sort(key=lambda p: (p["ended"], -p["id"]))
    else:
        # デフォルト：ID の降順（新しい順）
        poll_list.sort(key=lambda p: -p["id"])

    return render_template("polls.html", polls=poll_list, sort_mode=sort_mode)

@app.route("/poll/<int:poll_id>", methods=["GET", "POST"])
def vote(poll_id):
    poll = fetch_poll(poll_id)
    if poll is None:
        return "投票が見つかりません。", 404

    # ★ このブラウザがすでに投票済みなら「投票済みです」画面を表示
    voted_polls = session.get("voted_polls", [])
    if poll_id in voted_polls:
        return render_template("already_voted.html", poll=poll)

    # 終了していたら自動的に結果画面へ
    if is_poll_ended(poll):
        return redirect(url_for("results", poll_id=poll_id))

    # ここから投票処理（POST のときだけ）
    if request.method == "POST":
        conn = get_db()
        cur = conn.cursor()

        # 選択肢追加が許可されている場合
        if poll["allow_add_choice"]:
            new_choice = request.form.get("new_choice", "").strip()
            if new_choice and new_choice not in poll["choices"]:
                cur.execute(
                    "INSERT INTO choices (poll_id, text, vote_count) VALUES (?, ?, 0)",
                    (poll_id, new_choice),
                )
                poll["choices"].append(new_choice)
                poll["votes"][new_choice] = 0

        # 複数選択 or 単一選択
        if poll["allow_multi"]:
            selected = [
                c for c in request.form.getlist("choice") if c in poll["choices"]
            ]
        else:
            choice = request.form.get("choice")
            selected = [choice] if choice in poll["choices"] else []

        # 何も選ばれていないとき
        if not selected:
            conn.close()
            error = "少なくとも1つ選択してください。"
            return render_template("vote.html", poll=poll, error=error)

        # 票数を加算
        for c in selected:
            cur.execute(
                "UPDATE choices SET vote_count = vote_count + 1 WHERE poll_id = ? AND text = ?",
                (poll_id, c),
            )

        conn.commit()
        conn.close()

        # ★ このブラウザは、この投票に投票済みとして記録
        voted_polls = session.get("voted_polls", [])
        if poll_id not in voted_polls:
            voted_polls.append(poll_id)
            session["voted_polls"] = voted_polls

        return redirect(url_for("results", poll_id=poll_id))

    # GET（初回アクセス）のときは普通に投票画面を表示
    return render_template("vote.html", poll=poll)


@app.route("/poll/<int:poll_id>/results")
def results(poll_id):
    poll = fetch_poll(poll_id)
    if poll is None:
        return "投票が見つかりません。", 404

    ended = is_poll_ended(poll)
    can_show_results = not poll["hide_results_until_end"] or ended
    total = sum(poll["votes"].values())

    return render_template(
        "results.html",
        poll=poll,
        total=total,
        ended=ended,
        can_show_results=can_show_results,
    )


# ====== 管理ログイン ======

@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    error = None
    next_url = request.args.get("next") or url_for("admin_home")

    if request.method == "POST":
        username = request.form.get("username", "")
        password = request.form.get("password", "")
        if username == ADMIN_USERNAME and password == ADMIN_PASSWORD:
            session["admin_logged_in"] = True
            return redirect(next_url)
        else:
            error = "ユーザー名またはパスワードが違います。"

    return render_template("admin_login.html", error=error, next_url=next_url)


@app.route("/admin/logout")
@admin_login_required
def admin_logout():
    session.pop("admin_logged_in", None)
    return redirect(url_for("admin_login"))


# ====== 管理画面 ======

@app.route("/admin")
@admin_login_required
def admin_home():
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT
            p.*,
            COALESCE(SUM(c.vote_count), 0) AS total_votes
        FROM polls p
        LEFT JOIN choices c ON p.id = c.poll_id
        GROUP BY p.id
        ORDER BY p.id DESC
        """
    )
    rows = cur.fetchall()
    conn.close()

    now = datetime.now()
    poll_list = []
    for r in rows:
        end_time = (
            datetime.fromisoformat(r["end_time"]) if r["end_time"] else None
        )
        ended = end_time is not None and now >= end_time
        poll_list.append(
            {
                "id": r["id"],
                "question": r["question"],
                "ended": ended,
                "total": r["total_votes"],
                "created_at": r["created_at"],
                "end_time": r["end_time"],
            }
        )

    return render_template("admin.html", polls=poll_list)


@app.route("/admin/poll/<int:poll_id>/close", methods=["POST"])
@admin_login_required
def admin_close_poll(poll_id):
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        "UPDATE polls SET end_time = ? WHERE id = ?",
        (datetime.now().isoformat(), poll_id),
    )
    conn.commit()
    conn.close()
    return redirect(url_for("admin_home"))


@app.route("/admin/poll/<int:poll_id>/delete", methods=["POST"])
@admin_login_required
def admin_delete_poll(poll_id):
    conn = get_db()
    cur = conn.cursor()
    cur.execute("DELETE FROM choices WHERE poll_id = ?", (poll_id,))
    cur.execute("DELETE FROM polls WHERE id = ?", (poll_id,))
    conn.commit()
    conn.close()
    return redirect(url_for("admin_home"))


@app.route("/admin/poll/<int:poll_id>/duplicate", methods=["POST"])
@admin_login_required
def admin_duplicate_poll(poll_id):
    """投票を複製（票数は0でコピー）"""
    conn = get_db()
    cur = conn.cursor()

    cur.execute("SELECT * FROM polls WHERE id = ?", (poll_id,))
    row = cur.fetchone()
    if row is None:
        conn.close()
        return redirect(url_for("admin_home"))

    # 新しい poll を作成
    cur.execute(
        """
        INSERT INTO polls (
            question, end_time, allow_multi, anonymous,
            allow_add_choice, hide_results_until_end, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            row["question"],
            row["end_time"],  # 同じ終了日時にしておく
            row["allow_multi"],
            row["anonymous"],
            row["allow_add_choice"],
            row["hide_results_until_end"],
            datetime.now().isoformat(),
        ),
    )
    new_poll_id = cur.lastrowid

    # choices をコピー（vote_count は 0）
    cur.execute("SELECT * FROM choices WHERE poll_id = ?", (poll_id,))
    choices = cur.fetchall()
    for c in choices:
        cur.execute(
            "INSERT INTO choices (poll_id, text, vote_count) VALUES (?, ?, 0)",
            (new_poll_id, c["text"]),
        )

    conn.commit()
    conn.close()
    return redirect(url_for("admin_home"))

@app.route("/admin/poll/<int:poll_id>/export", methods=["GET"])
@admin_login_required
def admin_export_poll(poll_id):
    """投票結果をCSVでダウンロード"""
    poll = fetch_poll(poll_id)
    if poll is None:
        return "投票が見つかりません。", 404

    output = io.StringIO()
    writer = csv.writer(output)

    # ★ ヘッダーを日本語に変更
    writer.writerow(["選択肢", "票数"])

    for choice, count in poll["votes"].items():
        writer.writerow([choice, count])

    csv_body = output.getvalue()
    output.close()

    # ★ BOM（\ufeff）を先頭に付けて UTF-8 + Excel 対応
    csv_data = "\ufeff" + csv_body

    filename = f"poll_{poll_id}_results.csv"
    return Response(
        csv_data,
        mimetype="text/csv; charset=utf-8",  # ★ 文字コードを明示
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )

# ====== 起動前に DB 初期化 ======

init_db()

if __name__ == "__main__":
    app.run(debug=False)
