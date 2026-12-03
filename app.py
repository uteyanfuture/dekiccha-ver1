import hashlib
import html
import json
import re
from datetime import date, datetime, timedelta, timezone
from io import BytesIO

import requests
import streamlit as st

# =========================================================
# 0. 基本設定
# =========================================================
st.set_page_config(
    page_title="DEKICCHA | 学習計画・KPT",
    page_icon="📘",
    layout="wide",
    initial_sidebar_state="collapsed",
)

JST = timezone(timedelta(hours=9))
TODAY = datetime.now(JST).date()
WEEKDAYS = ["月", "火", "水", "木", "金", "土", "日"]
MOODS = ["🔥 集中モード", "😊 充実！", "😴 眠い...", "🤔 もやもや", "🌈 のんびり"]
MAX_TASKS = 6
KPT_MAX = 5
APP_VERSION = "2026-12-03 kpt-v3"
# カテゴリ → (入力欄キー接頭辞, 項目数キー接頭辞)
KPT_CFG = {"k": ("kk_", "nk_"), "p": ("pp_", "np_"), "t": ("tt_", "ntt_")}
REACTS = [("👏", "すごい！"), ("🔥", "燃えてる！"), ("🙌", "わかる！")]
AVATARS = ["🦊", "🐼", "🐯", "🐸", "🐧", "🐻", "🦉", "🐶"]
TAPES = [
    "rgba(74,222,128,.55)", "rgba(244,114,182,.55)", "rgba(251,191,36,.55)",
    "rgba(129,140,248,.55)", "rgba(56,189,248,.55)",
]
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# ウィジェットのキー接頭辞（週を切り替えても入力が消えないよう保持する）
KEEP_PREFIXES = ("yg_", "mg_", "mv_", "ba_", "bd_", "mood_", "td_", "tx_", "kk_", "pp_", "tt_", "nt_", "nk_", "np_", "ntt_")


def esc(s):
    return html.escape(str(s or ""))


def esc_ml(s):
    """複数行テキストをHTML用に変換（改行は <br>）。1行の文字列にしてMarkdownの解釈崩れを防ぐ"""
    return esc(nl(s)).replace("\n", "<br>")


def nl(s):
    """改行コードを \n に統一"""
    return str(s or "").replace("\r\n", "\n").replace("\r", "\n")


def monday_of(d):
    return d - timedelta(days=d.weekday())


def md(d):
    return f"{d.month:02d}/{d.day:02d}"


def val(key, default=""):
    v = st.session_state.get(key, default)
    return default if v is None else v


def to_bool(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    return str(v).strip().lower() in ("true", "1", "yes", "y", "済", "✓")


def to_int(v, default=0):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


# =========================================================
# 1. セッション初期値
# =========================================================
_ss = st.session_state
_ss.setdefault("user", None)  # {"email", "nickname", "hash"}
_ss.setdefault("week_start", monday_of(TODAY))
_ss.setdefault("celebrated", set())
_ss.setdefault("peer_posts", [])
_ss.setdefault("store", {})
_ss.setdefault("saved_dates", set())
_ss.setdefault("pdf_bytes", None)

# 週を切り替えると、画面に出ないウィジェットの値が消える仕様への対策
for _k, _v in _ss.store.items():
    if _k not in _ss:
        _ss[_k] = _v


# =========================================================
# 2. GAS API 通信
# =========================================================
def call_gas(action, payload):
    """GASウェブアプリへPOSTし、返却JSON(dict)を返す。失敗時は {"ok": False, "error": ...}"""
    try:
        url = st.secrets["gas_url"]
    except Exception:
        return {"ok": False, "error": "Secrets に gas_url が設定されていません。"}
    try:
        r = requests.post(url, json={"action": action, "payload": payload}, timeout=30)
        r.raise_for_status()
        data = r.json()
    except requests.exceptions.Timeout:
        return {"ok": False, "error": "通信がタイムアウトしました。もう一度試してください。"}
    except ValueError:
        return {"ok": False, "error": "GASの応答がJSONではありません。ウェブアプリのアクセス権限（全員）を確認してください。"}
    except Exception as e:
        return {"ok": False, "error": f"通信に失敗しました: {e}"}
    if not isinstance(data, dict):
        return {"ok": False, "error": "GASの応答形式が想定と違います。"}
    return data


def err_text(res):
    return str(res.get("error") or res.get("message") or "不明なエラーが発生しました。")


def hash_pw(pw):
    return hashlib.sha256(pw.encode("utf-8")).hexdigest()


# =========================================================
# 3. GAS応答 → セッション反映
# =========================================================
def parse_date(v):
    s = str(v or "").strip()
    if not s:
        return None
    try:
        if "T" in s:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            if dt.tzinfo:
                dt = dt.astimezone(JST)
            return dt.date()
        return date.fromisoformat(s[:10])
    except ValueError:
        m = re.match(r"(\d{4})/(\d{1,2})/(\d{1,2})", s)
        if m:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        return None


def parse_tasks(v):
    if isinstance(v, str):
        try:
            v = json.loads(v) if v.strip() else []
        except ValueError:
            v = []
    out = []
    if isinstance(v, list):
        for t in v:
            if isinstance(t, dict):
                out.append({"text": str(t.get("text", "")), "done": to_bool(t.get("done", False))})
    return out


def parse_reacts(r):
    rc = {e: 0 for e, _ in REACTS}
    src = r.get("reacts") or r.get("reactions")
    if isinstance(src, str):
        try:
            src = json.loads(src)
        except ValueError:
            src = None
    if isinstance(src, dict):
        for e in rc:
            rc[e] = to_int(src.get(e, 0))
    aliases = {"👏": ("clap", "react_clap", "👏"), "🔥": ("fire", "react_fire", "🔥"), "🙌": ("hands", "react_hands", "🙌")}
    for e, keys in aliases.items():
        for k in keys:
            if k in r:
                rc[e] = to_int(r[k])
    return rc


def parse_square(rows, my_email):
    posts = {}
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        name = str(r.get("nickname") or "ななし")
        pid = str(r.get("post_id") or f"{name}_{r.get('date_str', '')}")
        mine = str(r.get("email", "")).strip().lower() == my_email
        h = sum(ord(ch) for ch in name)
        posts[pid] = {
            "post_id": pid,
            "name": name,
            "avatar": "🧑‍🎓" if mine else AVATARS[h % len(AVATARS)],
            "date": str(r.get("date_str", "")),
            "mood": str(r.get("mood", "")),
            "tasks": parse_tasks(r.get("tasks_json")),
            "k": nl(r.get("k", "")),
            "p": nl(r.get("p", "")),
            "t": nl(r.get("t", "")),
            "reacts": parse_reacts(r),
            "tape": TAPES[h % len(TAPES)],
            "mine": mine,
        }
    return list(posts.values())[::-1]  # 新しい投稿を上に


def kpt_items(cat, ds):
    """入力済み（空でない）の項目リスト"""
    pref, _ = KPT_CFG[cat]
    items = []
    for i in range(KPT_MAX):
        v = str(val(f"{pref}{ds}_{i}", "")).strip()
        if v:
            items.append(v)
    return items


def kpt_text(cat, ds):
    """複数項目を改行区切りの1文字列にする（GAS・広場・PDF共通の形式）"""
    return "\n".join(kpt_items(cat, ds))


def set_kpt(cat, ds, text):
    """改行区切りの文字列を、項目ごとの入力欄キーへ展開する（6行目以降は5項目目にまとめる）"""
    pref, ncount = KPT_CFG[cat]
    lines = [ln.strip() for ln in nl(text).split("\n") if ln.strip()]
    if len(lines) > KPT_MAX:
        lines = lines[:KPT_MAX - 1] + [" ／ ".join(lines[KPT_MAX - 1:])]
    for i, ln in enumerate(lines):
        st.session_state[f"{pref}{ds}_{i}"] = ln
    st.session_state[f"{ncount}{ds}"] = max(1, len(lines))


def bulletize(text):
    """表示用：各行の先頭を「・」にそろえる"""
    lines = [re.sub(r"^[\s・•●○▪\-－*＊]+", "", ln).strip() for ln in nl(text).split("\n")]
    return "\n".join("・" + ln for ln in lines if ln)


def add_kpt(cat, ds):
    ncount = KPT_CFG[cat][1]
    st.session_state[f"{ncount}{ds}"] = min(KPT_MAX, st.session_state.get(f"{ncount}{ds}", 1) + 1)


def apply_sample():
    """初回ログイン用のサンプルデータ"""
    ss = st.session_state
    for i, v in enumerate(["第一志望校合格！", "模試でA判定をとる！", "毎日自習の習慣化", "", ""]):
        ss[f"yg_{i}"] = v
    for i, (g, v) in enumerate([
        ("英単語帳1周", "長文をスラスラ読んで自信を持つ"),
        ("数学ⅠA苦手克服", "偏差値60を突破して安心する"),
    ]):
        ss[f"mg_{i}"] = g
        ss[f"mv_{i}"] = v
    for i, (t, dn) in enumerate([("英単語 100個復習", True), ("数学2次関数5問", False), ("英語長文1題", False)]):
        ss[f"ba_{i}"] = t
        ss[f"bd_{i}"] = dn

    y = (TODAY - timedelta(days=1)).isoformat()
    ss[f"mood_{y}"] = "🔥 集中モード"
    for k, (t, dn) in enumerate([("英単語 100個復習", True), ("数学 2次関数 5問", True), ("英語長文 1題", False)]):
        ss[f"tx_{y}_{k}"] = t
        ss[f"td_{y}_{k}"] = dn
    set_kpt("k", y, "朝の30分で英単語完璧にできた！\n音読も続けられた")
    set_kpt("p", y, "数学の応用問題に時間かかりすぎた\n英語長文が終わらなかった")
    set_kpt("t", y, "明日はタイマーで20分測ってやる！\n英語長文 1題")

    t0 = TODAY.isoformat()
    ss[f"mood_{t0}"] = "😴 眠い..."
    for k, t in enumerate(["英単語 100個復習", f"英語長文 1題 ({md(TODAY - timedelta(days=1))} T反映)", "物理演習"]):
        ss[f"tx_{t0}_{k}"] = t
        ss[f"td_{t0}_{k}"] = False


def load_user_data(res, email, nickname, pw_hash):
    """login 成功時の応答をセッションへ展開する"""
    ss = st.session_state
    for k in list(ss.keys()):
        if isinstance(k, str) and k.startswith(KEEP_PREFIXES):
            del ss[k]
    ss.store = {}
    ss.saved_dates = set()
    ss.pdf_bytes = None

    goals = res.get("goals") or []
    logs = res.get("logs") or []
    if not goals and not logs:
        apply_sample()
    else:
        for r in goals:
            if not isinstance(r, dict):
                continue
            cat, idx = str(r.get("category", "")), to_int(r.get("idx"), -1)
            t1, t2 = str(r.get("text1", "") or ""), str(r.get("text2", "") or "")
            if cat == "year" and 0 <= idx < 5:
                ss[f"yg_{idx}"] = t1
            elif cat == "month" and 0 <= idx < 10:
                ss[f"mg_{idx}"] = t1
                ss[f"mv_{idx}"] = t2
            elif cat == "action" and 0 <= idx < 15:
                ss[f"ba_{idx}"] = t1
                ss[f"bd_{idx}"] = to_bool(r.get("done", False))
        for r in logs:
            if not isinstance(r, dict):
                continue
            d = parse_date(r.get("date"))
            if d is None:
                continue
            ds = d.isoformat()
            ss.saved_dates.add(ds)
            mood = str(r.get("mood", "") or "")
            if mood in MOODS:
                ss[f"mood_{ds}"] = mood
            tasks = parse_tasks(r.get("tasks_json"))[:MAX_TASKS]
            for k, t in enumerate(tasks):
                ss[f"tx_{ds}_{k}"] = t["text"]
                ss[f"td_{ds}_{k}"] = t["done"]
            ss[f"nt_{ds}"] = max(3, len(tasks))
            set_kpt("k", ds, r.get("k", ""))
            set_kpt("p", ds, r.get("p", ""))
            set_kpt("t", ds, r.get("t", ""))

    # 読み込み時点で完了済みの日は、風船を飛ばさない
    ss.celebrated = set()
    for k in list(ss.keys()):
        if isinstance(k, str) and k.startswith("tx_"):
            ds = k.split("_")[1]
            total, done = day_counts(ds)
            if total > 0 and total == done:
                ss.celebrated.add(ds)

    ss.peer_posts = parse_square(res.get("square"), email)
    ss.week_start = monday_of(TODAY)
    ss.user = {"email": email, "nickname": nickname, "hash": pw_hash}


# =========================================================
# 4. データ集計・コールバック
# =========================================================
def day_counts(ds):
    total = done = 0
    for k in range(MAX_TASKS):
        if str(val(f"tx_{ds}_{k}", "")).strip():
            total += 1
            if val(f"td_{ds}_{k}", False):
                done += 1
    return total, done


def streak():
    d = TODAY
    if day_counts(d.isoformat())[1] == 0:
        d -= timedelta(days=1)
    n = 0
    while n < 365 and day_counts(d.isoformat())[1] > 0:
        n += 1
        d -= timedelta(days=1)
    return n


def add_task(ds):
    st.session_state[f"nt_{ds}"] = min(MAX_TASKS, st.session_state.get(f"nt_{ds}", 3) + 1)


def carry_over(ds, next_ds, d):
    """Tの各行（・や-などの箇条書き記号は外す）を、明日の計画の空き枠へ1行ずつ追加する"""
    items = []
    for line in kpt_items("t", ds):
        line = re.sub(r"^[\s・•●○▪\-－*＊]+", "", line).strip()
        if line:
            items.append(line)
    if not items:
        return
    added = 0
    for item in items:
        slot = next((k for k in range(MAX_TASKS) if not str(val(f"tx_{next_ds}_{k}", "")).strip()), None)
        if slot is None:
            break
        st.session_state[f"tx_{next_ds}_{slot}"] = f"{item} ({md(d)} T反映)"
        st.session_state[f"td_{next_ds}_{slot}"] = False
        st.session_state[f"nt_{next_ds}"] = max(st.session_state.get(f"nt_{next_ds}", 3), slot + 1)
        added += 1
    if added == len(items):
        st.toast(f"明日の計画に {added} 件入れたよ 🔁")
    elif added:
        st.toast(f"明日の枠がいっぱいのため {added}/{len(items)} 件だけ入れました")
    else:
        st.toast("明日の枠がいっぱいです")


def shift_week(days):
    st.session_state.week_start = st.session_state.week_start + timedelta(days=days)


def this_week():
    st.session_state.week_start = monday_of(TODAY)


def collect_day(d):
    ds = d.isoformat()
    tasks = []
    for k in range(MAX_TASKS):
        t = str(val(f"tx_{ds}_{k}", "")).strip()
        if t:
            tasks.append({"text": t, "done": bool(val(f"td_{ds}_{k}", False))})
    return {
        "date": d,
        "mood": val(f"mood_{ds}", "") or "",
        "tasks": tasks,
        "k": kpt_text("k", ds),
        "p": kpt_text("p", ds),
        "t": kpt_text("t", ds),
    }


def goals_rows():
    rows = []
    for i in range(5):
        rows.append({"category": "year", "idx": i, "text1": str(val(f"yg_{i}", "")), "text2": "", "done": False})
    for i in range(10):
        rows.append({"category": "month", "idx": i, "text1": str(val(f"mg_{i}", "")),
                     "text2": str(val(f"mv_{i}", "")), "done": False})
    for i in range(15):
        rows.append({"category": "action", "idx": i, "text1": str(val(f"ba_{i}", "")), "text2": "",
                     "done": bool(val(f"bd_{i}", False))})
    return rows


def week_log_rows(week_dates):
    rows = []
    for d in week_dates:
        day = collect_day(d)
        has_content = bool(day["tasks"] or day["mood"] or day["k"] or day["p"] or day["t"])
        if not has_content and d.isoformat() not in st.session_state.saved_dates:
            continue  # 空の日は、過去に保存済みでない限り送らない
        rows.append({
            "date": d.isoformat(),
            "mood": day["mood"],
            "tasks_json": json.dumps(day["tasks"], ensure_ascii=False),
            "k": day["k"], "p": day["p"], "t": day["t"],
        })
    return rows


def now_label():
    return datetime.now(JST).strftime("%H:%M")


def save_goals():
    email = st.session_state.user["email"]
    with st.spinner("目標を保存中…"):
        res = call_gas("save_goals", {"email": email, "rows": goals_rows()})
    if res.get("ok"):
        st.session_state.goals_saved_at = now_label()
        st.toast("目標を保存しました 💾")
    else:
        st.error(f"保存に失敗しました：{err_text(res)}")


def save_week(week_dates):
    email = st.session_state.user["email"]
    rows = week_log_rows(week_dates)
    if not rows:
        st.toast("保存する記録がまだありません")
        return
    with st.spinner("今週の記録を保存中…"):
        res = call_gas("save_logs", {"email": email, "rows": rows})
    if res.get("ok"):
        st.session_state.saved_dates.update(r["date"] for r in rows)
        st.session_state.week_saved_at = now_label()
        st.toast("今週の記録を保存しました 💾")
    else:
        st.error(f"保存に失敗しました：{err_text(res)}")


def share_today():
    ss = st.session_state
    u = ss.user
    day = collect_day(TODAY)
    if not day["tasks"] and not (day["k"] or day["p"] or day["t"]):
        st.toast("今日の計画かKPTを入力してからシェアしてね")
        return
    pid = f"{hashlib.sha256(u['email'].encode('utf-8')).hexdigest()[:10]}_{TODAY.isoformat()}"
    date_str = f"{TODAY.month}/{TODAY.day} ({WEEKDAYS[TODAY.weekday()]})"
    mood = day["mood"] or "🙂 ふつう"
    res = call_gas("share_square", {
        "post_id": pid, "email": u["email"], "nickname": u["nickname"], "date_str": date_str, "mood": mood,
        "tasks_json": json.dumps(day["tasks"], ensure_ascii=False), "k": day["k"], "p": day["p"], "t": day["t"],
    })
    if not res.get("ok"):
        st.toast(f"シェアに失敗しました：{err_text(res)}")
        return
    old = next((p for p in ss.peer_posts if p["post_id"] == pid), None)
    post = {
        "post_id": pid, "name": u["nickname"], "avatar": "🧑‍🎓", "date": date_str, "mood": mood,
        "tasks": day["tasks"], "k": day["k"], "p": day["p"], "t": day["t"],
        "reacts": old["reacts"] if old else {e: 0 for e, _ in REACTS},
        "tape": "rgba(56,189,248,.55)", "mine": True,
    }
    ss.peer_posts = [post] + [p for p in ss.peer_posts if p["post_id"] != pid]
    st.toast("広場にシェアしました 🎉")


def react(idx, emoji):
    p = st.session_state.peer_posts[idx]
    res = call_gas("react_square", {"post_id": p["post_id"], "emoji": emoji})
    if res.get("ok"):
        p["reacts"][emoji] += 1
    else:
        st.toast(f"リアクションに失敗しました：{err_text(res)}")


def refresh_square():
    u = st.session_state.user
    res = call_gas("login", {"email": u["email"], "password_hash": u["hash"]})
    if res.get("ok"):
        st.session_state.peer_posts = parse_square(res.get("square"), u["email"])
        st.toast("広場を更新しました 🔄")
    else:
        st.toast(f"更新に失敗しました：{err_text(res)}")


def logout():
    st.session_state.clear()


# =========================================================
# 5a. CSS（シックなダーク × 手帳の遊び心）
# =========================================================
st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=Zen+Maru+Gothic:wght@400;500;700;900&display=swap');
.stApp, .stApp input, .stApp textarea, .stApp button, .stMarkdown, .stApp label {
    font-family: 'Zen Maru Gothic', 'Hiragino Maru Gothic ProN', 'Hiragino Sans', sans-serif;
}
.stApp { background: #131720; color: #e2e8f0; }
.block-container { padding-top: 1.2rem; padding-bottom: 4rem; max-width: 1400px; }
header[data-testid="stHeader"] { background: transparent; }

/* ブランド */
.brand { display:flex; align-items:center; gap:12px; padding-bottom:10px; margin-bottom:6px; }
.brand .dot { width:14px; height:14px; border-radius:50%; background:#38bdf8; box-shadow: 14px 6px 0 -3px #818cf8;
    animation: bob 3.2s ease-in-out infinite; }
@keyframes bob { 0%,100% { transform: translateY(0) } 50% { transform: translateY(-4px) } }
.brand .name { font-size:1.45rem; font-weight:900; color:#fff; letter-spacing:.06em; margin-left:10px; }
.brand .sub { color:#94a3b8; font-size:.95rem; border-left:1px solid #334155; padding-left:12px; }

/* タブ */
.stTabs [data-baseweb="tab-list"] { gap: 10px; border-bottom: 1px solid #263041; }
.stTabs [data-baseweb="tab"] { color:#94a3b8; font-weight:700; font-size:1rem; padding: 8px 14px; }
.stTabs [aria-selected="true"] { color:#38bdf8 !important; }
.stTabs [data-baseweb="tab-highlight"] { background-color:#38bdf8; }

/* パネル */
div[data-testid="stVerticalBlockBorderWrapper"] { border-radius: 14px; border-color: #2a3447 !important; background: #181e2a; }
.ptitle { font-size:.98rem; font-weight:900; color:#f8fafc; margin:0 0 8px; }
.ptitle small { color:#64748b; font-weight:500; margin-left:6px; }

/* 入力 */
.stTextInput input { background:#131720 !important; border:1px solid #2f3b50 !important; color:#e2e8f0 !important;
    border-radius:10px !important; }
.stTextInput input:focus { border-color:#38bdf8 !important; box-shadow: 0 0 0 1px #38bdf8 !important; }
.stTextInput input::placeholder { color:#566178 !important; }
/* KPT入力欄：パステル背景 × 黒文字 */
div[class*="st-key-kk_"] div[data-baseweb="input"] { background:#dcfce7 !important; border:2px solid #10b981 !important; border-radius:10px !important; }
div[class*="st-key-pp_"] div[data-baseweb="input"] { background:#fee2e2 !important; border:2px solid #ef4444 !important; border-radius:10px !important; }
div[class*="st-key-tt_"] div[data-baseweb="input"] { background:#e0f2fe !important; border:2px solid #3b82f6 !important; border-radius:10px !important; }
div[class*="st-key-kk_"] div[data-baseweb="base-input"], div[class*="st-key-kk_"] input { background:#dcfce7 !important; }
div[class*="st-key-pp_"] div[data-baseweb="base-input"], div[class*="st-key-pp_"] input { background:#fee2e2 !important; }
div[class*="st-key-tt_"] div[data-baseweb="base-input"], div[class*="st-key-tt_"] input { background:#e0f2fe !important; }
div[class*="st-key-kk_"] input, div[class*="st-key-pp_"] input, div[class*="st-key-tt_"] input {
    border:0 !important; box-shadow:none !important;
    color:#0f172a !important; -webkit-text-fill-color:#0f172a !important; caret-color:#0f172a !important; color-scheme:light !important;
    font-weight:500; }
div[class*="st-key-kk_"] input:focus, div[class*="st-key-pp_"] input:focus, div[class*="st-key-tt_"] input:focus {
    border:0 !important; box-shadow:none !important; }
div[class*="st-key-kk_"] input::placeholder, div[class*="st-key-pp_"] input::placeholder, div[class*="st-key-tt_"] input::placeholder {
    color:#64748b !important; -webkit-text-fill-color:#64748b !important; opacity:1 !important; }
div[class*="st-key-kk_"] div[data-baseweb="input"]:focus-within { box-shadow:0 0 0 2px rgba(16,185,129,.35); }
div[class*="st-key-pp_"] div[data-baseweb="input"]:focus-within { box-shadow:0 0 0 2px rgba(239,68,68,.35); }
div[class*="st-key-tt_"] div[data-baseweb="input"]:focus-within { box-shadow:0 0 0 2px rgba(59,130,246,.35); }
/* --- 保険：placeholderの先頭 [K]/[P]/[T] で判定（st-keyクラスが無い古いStreamlitでも効く） --- */
input[placeholder^="[K]"] { background:#dcfce7 !important; color:#0f172a !important; -webkit-text-fill-color:#0f172a !important; caret-color:#0f172a !important; color-scheme:light !important; border:0 !important; box-shadow:none !important; font-weight:500; }
input[placeholder^="[K]"]::placeholder { color:#64748b !important; -webkit-text-fill-color:#64748b !important; opacity:1 !important; }
div[data-baseweb="input"]:has(input[placeholder^="[K]"]), div[data-baseweb="base-input"]:has(input[placeholder^="[K]"]) { background:#dcfce7 !important; }
div[data-baseweb="input"]:has(input[placeholder^="[K]"]) { border:2px solid #10b981 !important; border-radius:10px !important; }
div[data-baseweb="input"]:has(input[placeholder^="[K]"]):focus-within { box-shadow:0 0 0 2px rgba(16,185,129,.35); }
input[placeholder^="[P]"] { background:#fee2e2 !important; color:#0f172a !important; -webkit-text-fill-color:#0f172a !important; caret-color:#0f172a !important; color-scheme:light !important; border:0 !important; box-shadow:none !important; font-weight:500; }
input[placeholder^="[P]"]::placeholder { color:#64748b !important; -webkit-text-fill-color:#64748b !important; opacity:1 !important; }
div[data-baseweb="input"]:has(input[placeholder^="[P]"]), div[data-baseweb="base-input"]:has(input[placeholder^="[P]"]) { background:#fee2e2 !important; }
div[data-baseweb="input"]:has(input[placeholder^="[P]"]) { border:2px solid #ef4444 !important; border-radius:10px !important; }
div[data-baseweb="input"]:has(input[placeholder^="[P]"]):focus-within { box-shadow:0 0 0 2px rgba(239,68,68,.35); }
input[placeholder^="[T]"] { background:#e0f2fe !important; color:#0f172a !important; -webkit-text-fill-color:#0f172a !important; caret-color:#0f172a !important; color-scheme:light !important; border:0 !important; box-shadow:none !important; font-weight:500; }
input[placeholder^="[T]"]::placeholder { color:#64748b !important; -webkit-text-fill-color:#64748b !important; opacity:1 !important; }
div[data-baseweb="input"]:has(input[placeholder^="[T]"]), div[data-baseweb="base-input"]:has(input[placeholder^="[T]"]) { background:#e0f2fe !important; }
div[data-baseweb="input"]:has(input[placeholder^="[T]"]) { border:2px solid #3b82f6 !important; border-radius:10px !important; }
div[data-baseweb="input"]:has(input[placeholder^="[T]"]):focus-within { box-shadow:0 0 0 2px rgba(59,130,246,.35); }

/* KPTの「＋」ボタンは小さく */
div[class*="st-key-addK_"] button, div[class*="st-key-addP_"] button, div[class*="st-key-addT_"] button {
    padding: 0 6px; min-height: 2.3rem; font-size:.8rem; }

/* ボタン */
.stButton > button { border-radius: 999px; border:1px solid #334155; background:#1c2433; color:#cbd5e1;
    font-weight:700; transition: transform .15s ease, border-color .15s ease, background .15s ease; }
.stButton > button:hover { border-color:#38bdf8; color:#38bdf8; transform: translateY(-2px) rotate(-1deg); background:#1a2a3a; }
.stButton > button:active { transform: scale(.96); }
.stDownloadButton > button { border-radius:999px; background:#38bdf8; color:#0b1220; border:0; font-weight:900; }
.stDownloadButton > button:hover { background:#7dd3fc; color:#0b1220; transform: translateY(-2px) rotate(-1deg); }

/* ヒーロー */
.hero { display:flex; align-items:center; justify-content:space-between; gap:18px; flex-wrap:wrap;
    background: linear-gradient(135deg, #1a2333 0%, #18202e 60%, #1b2a3d 100%);
    border:1px solid #2a3447; border-radius:16px; padding:16px 20px; margin: 8px 0 14px; }
.hero h3 { margin:0 0 2px; font-size:1.2rem; font-weight:900; color:#fff; }
.hero p { margin:0; color:#94a3b8; font-size:.88rem; }
.stats { display:flex; gap:12px; flex-wrap:wrap; }
.stat { background:#131720; border:1px solid #2a3447; border-radius:14px; padding:8px 14px; min-width:104px; text-align:center; }
.stat b { display:block; font-size:1.35rem; color:#38bdf8; font-weight:900; }
.stat span { font-size:.72rem; color:#94a3b8; }
.ring { --p: 0; width:64px; height:64px; border-radius:50%;
    background: conic-gradient(#38bdf8 calc(var(--p) * 1%), #2a3447 0);
    display:flex; align-items:center; justify-content:center; }
.ring i { width:50px; height:50px; border-radius:50%; background:#131720; display:flex; align-items:center;
    justify-content:center; font-style:normal; font-weight:900; font-size:.9rem; color:#e2e8f0; }

/* 週見出し */
.weekbar { display:grid; grid-template-columns: 1fr 2.3fr 2.7fr; gap:1rem; padding:10px 16px; margin: 4px 0 8px;
    background:#2b3548; border-radius:12px; font-weight:900; color:#e2e8f0; font-size:.95rem; }

/* 日付セル */
.datecell { position:relative; text-align:center; padding: 6px 0 4px; }
.datecell .md { font-size:1.45rem; font-weight:900; color:#f1f5f9; letter-spacing:.02em; }
.datecell .wk { color:#94a3b8; font-weight:700; margin-left:4px; font-size:1rem; }
.datecell.today .md { color:#38bdf8; }
.today-badge { display:inline-block; background:#38bdf8; color:#0b1220; font-size:.66rem; font-weight:900;
    border-radius:999px; padding:1px 8px; margin-left:6px; vertical-align:middle; }
.mini { height:6px; border-radius:99px; background:#2a3447; margin:8px 14px 2px; overflow:hidden; }
.mini i { display:block; height:100%; background:linear-gradient(90deg,#38bdf8,#818cf8); border-radius:99px; transition: width .4s ease; }
.minilabel { font-size:.74rem; color:#64748b; }
.stamp { position:absolute; right:2px; top:-4px; transform: rotate(-14deg); border:2px solid #34d399; color:#34d399;
    font-weight:900; font-size:.8rem; padding:1px 8px; border-radius:8px; background:rgba(52,211,153,.08);
    animation: pop .5s cubic-bezier(.2,1.6,.4,1) both; }
@keyframes pop { from { transform: rotate(-14deg) scale(2.2); opacity:0 } to { transform: rotate(-14deg) scale(1); opacity:1 } }

/* みんなの広場 */
.sq-head { color:#94a3b8; font-size:.9rem; margin: 2px 0 14px; }
.peer { position:relative; background:#1c2432; border:1px solid #2f3b50; border-radius:14px; padding:20px 20px 14px;
    margin: 14px 0 6px; transform: rotate(var(--rot)); transition: transform .2s ease, border-color .2s ease; }
.peer:hover { transform: rotate(0deg) translateY(-3px); border-color:#38bdf8; }
.tape { position:absolute; top:-10px; left:26px; width:74px; height:20px; transform: rotate(-4deg); border-radius:3px;
    background-image: repeating-linear-gradient(45deg, rgba(255,255,255,.18) 0 4px, transparent 4px 8px); }
.peer-head { display:flex; align-items:center; gap:12px; flex-wrap:wrap; }
.avatar { width:46px; height:46px; border-radius:50%; background:#2a3447; display:flex; align-items:center; justify-content:center; font-size:1.6rem; }
.pname { font-size:1.15rem; font-weight:900; color:#fff; flex:1; }
.pdate { border:1px dashed #475569; border-radius:999px; padding:3px 12px; font-size:.82rem; color:#cbd5e1; font-weight:700; }
.peer-body { display:grid; grid-template-columns: 1fr 1.25fr; gap:16px; margin-top:14px; }
.sec { font-weight:900; font-size:.86rem; color:#94a3b8; margin-bottom:6px; }
.pt { display:flex; align-items:center; gap:8px; padding:5px 0; border-bottom:1px dashed #334155; font-size:.9rem; color:#e2e8f0; }
.pt .cb { width:17px; height:17px; border:1.5px solid #64748b; border-radius:5px; display:inline-flex; align-items:center;
    justify-content:center; font-size:.7rem; color:#0b1220; flex:none; }
.pt.done .cb { background:#34d399; border-color:#34d399; }
.pt .ptx { flex:1; }
.pt.done .ptx { color:#94a3b8; }
.pt .ok { font-size:.72rem; color:#fbbf24; font-weight:700; }
.pk { border-radius:9px; padding:6px 10px; margin-bottom:6px; font-size:.86rem; font-weight:500; border:1px solid; }
.pk b { display:block; font-size:.7rem; letter-spacing:.04em; opacity:.85; }
.pk-k { border-color:#10b981; background:rgba(16,185,129,.12); color:#6ee7b7; }
.pk-p { border-color:#ef4444; background:rgba(239,68,68,.12); color:#fca5a5; }
.pk-t { border-color:#3b82f6; background:rgba(59,130,246,.12); color:#93c5fd; }
.share-note { color:#94a3b8; font-size:.85rem; }
@media (max-width: 800px) { .peer-body, .weekbar { grid-template-columns: 1fr; } }
@media (prefers-reduced-motion: reduce) { .brand .dot, .stamp { animation: none; } .peer, .stButton > button { transition:none; } }

/* 認証・ユーザーバー */
.auth-hero { text-align:center; margin: 26px 0 18px; }
.auth-hero h2 { font-size:1.6rem; font-weight:900; color:#fff; margin:0 0 6px; }
.auth-hero p { color:#94a3b8; margin:0; }
[data-testid="stForm"] { border:1px solid #2a3447; border-radius:14px; background:#181e2a; padding:18px; }
.userbar { color:#cbd5e1; font-weight:700; text-align:right; font-size:.92rem; }
.saved-note { color:#64748b; font-size:.8rem; }
</style>
""", unsafe_allow_html=True)


# =========================================================
# 5b. PDF 生成
# =========================================================
def make_pdf(week_days, week_start, goals, size="A4"):
    from reportlab.lib.colors import HexColor
    from reportlab.lib.pagesizes import A4, B5, landscape
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas

    FONT = "HeiseiKakuGo-W5"
    try:
        pdfmetrics.getFont(FONT)
    except KeyError:
        pdfmetrics.registerFont(UnicodeCIDFont(FONT))

    def clean(s):
        return "".join(ch for ch in str(s) if ord(ch) < 0x10000 and not (0x2600 <= ord(ch) <= 0x27BF) and ord(ch) != 0xFE0F)

    def wrap(s, width_pt, fsize):
        lines = []
        for para_line in clean(nl(s)).split("\n"):
            if not para_line.strip():
                continue
            cur = ""
            for ch in para_line:
                if pdfmetrics.stringWidth(cur + ch, FONT, fsize) > width_pt:
                    lines.append(cur)
                    cur = ch
                else:
                    cur += ch
            if cur:
                lines.append(cur)
        return lines

    page = landscape(A4 if size == "A4" else B5)
    PW, PH = page
    W0, H0 = 297, 210
    sc = min(PW / (W0 * mm), PH / (H0 * mm))
    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=page)
    c.setTitle("DEKICCHA 学習手帳")
    c.translate((PW - W0 * mm * sc) / 2, (PH - H0 * mm * sc) / 2)
    c.scale(sc, sc)

    def Y(v):
        return (H0 - v) * mm

    def text(x, y, s, fsize=8, color="#1e293b", align="l"):
        c.setFont(FONT, fsize)
        c.setFillColor(HexColor(color))
        if align == "c":
            c.drawCentredString(x * mm, Y(y), clean(s))
        else:
            c.drawString(x * mm, Y(y), clean(s))

    def para(x, y, wmm, s, fsize, lead, maxl, color="#1e293b"):
        lines = wrap(s, wmm * mm, fsize)
        if len(lines) > maxl:
            lines = lines[:maxl]
            lines[-1] = lines[-1][:-1] + "…"
        for i, ln in enumerate(lines):
            text(x, y + i * lead, ln, fsize, color)
        return len(lines)

    def box(x, ytop, w, h, fill=None, stroke="#cbd5e1", r=1.2):
        if fill:
            c.setFillColor(HexColor(fill))
        if stroke:
            c.setStrokeColor(HexColor(stroke))
            c.setLineWidth(0.4)
        c.roundRect(x * mm, Y(ytop + h), w * mm, h * mm, r * mm, stroke=1 if stroke else 0, fill=1 if fill else 0)

    def check(x, ytop, size_mm, done):
        box(x, ytop, size_mm, size_mm, fill="#0f172a" if done else None, stroke="#64748b", r=0.6)
        if done:
            c.setStrokeColor(HexColor("#ffffff"))
            c.setLineWidth(0.7)
            p = c.beginPath()
            p.moveTo((x + size_mm * 0.22) * mm, Y(ytop + size_mm * 0.55))
            p.lineTo((x + size_mm * 0.42) * mm, Y(ytop + size_mm * 0.78))
            p.lineTo((x + size_mm * 0.80) * mm, Y(ytop + size_mm * 0.25))
            c.drawPath(p, stroke=1, fill=0)

    def sec_title(x, y, label):
        c.setFillColor(HexColor("#0ea5e9"))
        c.rect(x * mm, Y(y + 0.6), 1.4 * mm, 4 * mm, stroke=0, fill=1)
        text(x + 3, y, label, 9, "#0f172a")

    # ヘッダー
    c.setFillColor(HexColor("#131720"))
    c.rect(0, Y(14), W0 * mm, 14 * mm, stroke=0, fill=1)
    c.setFillColor(HexColor("#38bdf8"))
    c.circle(12 * mm, Y(7), 1.6 * mm, stroke=0, fill=1)
    text(16, 9.2, "DEKICCHA", 13, "#ffffff")
    we = week_start + timedelta(days=6)
    text(48, 9, f"学習手帳   {week_start.year}/{md(week_start)} 〜 {md(we)}", 9, "#cbd5e1")

    c.setDash(2, 2)
    c.setStrokeColor(HexColor("#94a3b8"))
    c.setLineWidth(0.4)
    c.line(W0 / 2 * mm, Y(18), W0 / 2 * mm, Y(203))
    c.setDash()

    # ---- 左ページ：目標 ----
    x0, w = 10, W0 / 2 - 16
    sec_title(x0, 24, "年間目標")
    for i in range(5):
        yt = 27 + i * 6
        box(x0, yt, w, 5)
        text(x0 + 2, yt + 3.6, f"0{i + 1}", 7, "#94a3b8")
        para(x0 + 10, yt + 3.6, w - 12, goals["year"][i], 8, 3, 1)

    n_m = max(5, max([i + 1 for i, (g, v) in enumerate(goals["month"]) if g or v] + [0]))
    sec_title(x0, 61, "今月の目標 ＆ 達成後の姿")
    for i in range(n_m):
        yt = 64 + i * 7
        g, v = goals["month"][i]
        box(x0, yt, 62, 6)
        text(x0 + 2, yt + 4.2, f"{i + 1:02d}", 7, "#94a3b8")
        para(x0 + 9, yt + 4.2, 51, g, 7.5, 3, 1)
        text(x0 + 64, yt + 4.2, "→", 9, "#0ea5e9")
        box(x0 + 70, yt, w - 70, 6)
        para(x0 + 72, yt + 4.2, w - 73, v, 7.5, 3, 1)

    y3 = 64 + n_m * 7 + 4
    sec_title(x0, y3, "直近2週間のアクション")
    acts = goals["actions"]
    n_a = max(6, max([i + 1 for i, (t, d) in enumerate(acts) if t] + [0]))
    cw = (w - 4) / 2
    for i in range(n_a):
        col, row = i % 2, i // 2
        yt = y3 + 3 + row * 6
        xx = x0 + col * (cw + 4)
        box(xx, yt, cw, 5)
        check(xx + 1.5, yt + 1, 3, acts[i][1] and bool(acts[i][0]))
        para(xx + 6, yt + 3.6, cw - 8, acts[i][0], 7.5, 3, 1)

    # ---- 右ページ：1週間 ----
    x1, w1 = W0 / 2 + 6, W0 / 2 - 16
    dW, tW = 20, 48
    kW = w1 - dW - tW
    box(x1, 19, w1, 6, fill="#1e293b", stroke=None)
    text(x1 + 4, 23.2, "日付", 7.5, "#ffffff")
    text(x1 + dW + 3, 23.2, "1日の予定", 7.5, "#ffffff")
    text(x1 + dW + tW + 3, 23.2, "1日のKPT", 7.5, "#ffffff")
    for i, day in enumerate(week_days):
        d = day["date"]
        yt = 26 + i * 24.3
        rh = 23.5
        box(x1, yt, w1, rh)
        c.setStrokeColor(HexColor("#cbd5e1"))
        c.setLineWidth(0.4)
        c.line((x1 + dW) * mm, Y(yt), (x1 + dW) * mm, Y(yt + rh))
        c.line((x1 + dW + tW) * mm, Y(yt), (x1 + dW + tW) * mm, Y(yt + rh))
        text(x1 + 2, yt + 7, md(d), 10, "#0f172a")
        text(x1 + 2, yt + 12, f"({WEEKDAYS[d.weekday()]})", 8, "#475569")
        mood = day["mood"].split(" ", 1)[-1] if day["mood"] else ""
        if mood:
            para(x1 + 2, yt + 17, dW - 3, mood, 6.5, 3, 2, "#64748b")
        ty = yt + 4
        for t in day["tasks"]:
            lines = wrap(t["text"], (tW - 9) * mm, 7)[:2]
            if ty + 3.2 * len(lines) > yt + rh:
                break
            check(x1 + dW + 2, ty - 2.6, 3, t["done"])
            for j, ln in enumerate(lines):
                text(x1 + dW + 6.5, ty + j * 3.2, ln, 7, "#94a3b8" if t["done"] else "#1e293b")
            ty += 3.2 * len(lines) + 1.2
        for idx, (lab, key, col) in enumerate([("K", "k", "#10b981"), ("P", "p", "#ef4444"), ("T", "t", "#3b82f6")]):
            by = yt + 1.5 + idx * 7.4
            c.setFillColor(HexColor(col))
            c.roundRect((x1 + dW + tW + 2) * mm, Y(by + 3.2), 3.2 * mm, 3.2 * mm, 0.8 * mm, stroke=0, fill=1)
            text(x1 + dW + tW + 2.75, by + 2.45, lab, 6.5, "#ffffff")
            para(x1 + dW + tW + 6.5, by + 2.4, kW - 8, bulletize(day[key]), 6.5, 3, 2)

    text(W0 / 2, 207, "決めるのは自分。シートは、計画をつくる『ものさし』です。", 7, "#94a3b8", "c")
    c.showPage()
    c.save()
    return buf.getvalue()


# =========================================================
# 5c. 画面部品
# =========================================================
def kpt_block(cat, ds, label, hint):
    """K/P/Tの1カテゴリ：1行入力欄を最大5つまで、右の＋ボタンで増やす"""
    pref, ncount = KPT_CFG[cat]
    n = st.session_state.get(f"{ncount}{ds}", 1)
    for i in range(n):
        a, b = st.columns([0.86, 0.14], vertical_alignment="center")
        a.text_input(
            label, key=f"{pref}{ds}_{i}", label_visibility="collapsed",
            placeholder=f"[{label}] {hint}" if i == 0 else f"[{label}] {i + 1}つめ",
        )
        if i == n - 1 and n < KPT_MAX:
            b.button(f"＋ {label}", key=f"add{label}_{ds}", on_click=add_kpt, args=(cat, ds), use_container_width=True)


def render_day(d, nxt):
    ds = d.isoformat()
    total, done = day_counts(ds)
    complete = total > 0 and done == total
    pct = int(done / total * 100) if total else 0
    is_today = d == TODAY

    with st.container(border=True):
        c1, c2, c3 = st.columns([1.0, 2.3, 2.7], gap="medium")
        with c1:
            stamp = '<div class="stamp">できた！</div>' if complete else ""
            badge = '<span class="today-badge">TODAY</span>' if is_today else ""
            st.markdown(
                f'<div class="datecell {"today" if is_today else ""}">{stamp}'
                f'<span class="md">{md(d)}</span><span class="wk">({WEEKDAYS[d.weekday()]})</span>{badge}'
                f'<div class="mini"><i style="width:{pct}%"></i></div>'
                f'<div class="minilabel">{done} / {total} できた</div></div>',
                unsafe_allow_html=True,
            )
            st.selectbox("気分", MOODS, index=None, placeholder="今日の気分は？", key=f"mood_{ds}", label_visibility="collapsed")
        with c2:
            n = st.session_state.get(f"nt_{ds}", 3)
            for k in range(n):
                a, b = st.columns([0.1, 0.9])
                a.checkbox("done", key=f"td_{ds}_{k}", label_visibility="collapsed")
                b.text_input("task", key=f"tx_{ds}_{k}", placeholder="やること…", label_visibility="collapsed")
            if n < MAX_TASKS:
                st.button("＋ 追加", key=f"add_{ds}", on_click=add_task, args=(ds,))
        with c3:
            kpt_block("k", ds, "K", "できたこと・うまくいった工夫")
            kpt_block("p", ds, "P", "課題・時間不足")
            kpt_block("t", ds, "T", "明日の修正案")
            if kpt_items("t", ds):
                st.button("🔁 Tを明日の計画に入れる", key=f"carry_{ds}", on_click=carry_over, args=(ds, nxt.isoformat(), d))

    if complete and ds not in st.session_state.celebrated:
        st.session_state.celebrated.add(ds)
        st.balloons()
        st.toast(f"{md(d)} 全部できた！おつかれさま 🎉")
    elif not complete:
        st.session_state.celebrated.discard(ds)


def peer_card_html(p, i):
    rot = "-0.5deg" if i % 2 == 0 else "0.6deg"
    tasks = ""
    for t in p["tasks"]:
        if not str(t["text"]).strip():
            continue
        cls = "done" if t["done"] else ""
        mark = "✓" if t["done"] else ""
        ok = '<span class="ok">✨ できた！</span>' if t["done"] else ""
        tasks += f'<div class="pt {cls}"><span class="cb">{mark}</span><span class="ptx">{esc(t["text"])}</span>{ok}</div>'
    kpt = ""
    for key, label, cls in (("k", "Keep", "k"), ("p", "Problem", "p"), ("t", "Try", "t")):
        if str(p[key]).strip():
            kpt += f'<div class="pk pk-{cls}"><b>{label}</b>{esc_ml(bulletize(p[key]))}</div>'
    return (
        f'<div class="peer" style="--rot:{rot}"><div class="tape" style="background-color:{p["tape"]}"></div>'
        f'<div class="peer-head"><div class="avatar">{p["avatar"]}</div><div class="pname">{esc(p["name"])}</div>'
        f'<div class="pdate">{esc(p["date"])} {esc(p["mood"])}</div></div>'
        f'<div class="peer-body"><div><div class="sec">📋 今日の計画</div>{tasks or "<div class=sec>まだ計画なし</div>"}</div>'
        f'<div><div class="sec">KPT</div>{kpt or "<div class=sec>まだ振り返りなし</div>"}</div></div></div>'
    )


# =========================================================
# 6. ログイン / 新規登録画面
# =========================================================
def auth_screen():
    st.markdown(
        '<div class="brand"><span class="dot"></span><span class="name">DEKICCHA</span>'
        '<span class="brand-sub sub">学習計画・KPT プラットフォーム</span></div>',
        unsafe_allow_html=True,
    )
    st.markdown(
        '<div class="auth-hero"><h2>おかえり、今日もいっちょやってみよう 📘</h2>'
        '<p>決めるのは自分。シートは、計画をつくる『ものさし』です。</p></div>',
        unsafe_allow_html=True,
    )
    _, mid, _ = st.columns([1, 1.5, 1])
    with mid:
        t_login, t_reg = st.tabs(["🔑 ログイン", "✨ 新規登録"])

        with t_login:
            with st.form("login_form"):
                email = st.text_input("メールアドレス", key="li_email", placeholder="you@example.com")
                pw = st.text_input("パスワード", type="password", key="li_pw")
                submitted = st.form_submit_button("ログイン", use_container_width=True)
            if submitted:
                email = email.strip().lower()
                if not EMAIL_RE.match(email) or not pw:
                    st.error("メールアドレスとパスワードを入力してください。")
                else:
                    pw_hash = hash_pw(pw)
                    with st.spinner("ログイン中…"):
                        res = call_gas("login", {"email": email, "password_hash": pw_hash})
                    if res.get("ok"):
                        load_user_data(res, email, str(res.get("nickname") or "ななし"), pw_hash)
                        st.rerun()
                    else:
                        st.error(err_text(res))

        with t_reg:
            with st.form("register_form"):
                r_email = st.text_input("メールアドレス", key="rg_email", placeholder="you@example.com")
                r_nick = st.text_input("ニックネーム（広場に表示されます）", key="rg_nick", max_chars=20)
                r_pw = st.text_input("パスワード（8文字以上）", type="password", key="rg_pw")
                r_pw2 = st.text_input("パスワード（確認）", type="password", key="rg_pw2")
                reg_submitted = st.form_submit_button("登録する", use_container_width=True)
            if reg_submitted:
                r_email = r_email.strip().lower()
                r_nick = r_nick.strip()
                if not EMAIL_RE.match(r_email):
                    st.error("メールアドレスの形式が正しくありません。")
                elif not r_nick:
                    st.error("ニックネームを入力してください。")
                elif len(r_pw) < 8:
                    st.error("パスワードは8文字以上にしてください。")
                elif r_pw != r_pw2:
                    st.error("確認用パスワードが一致しません。")
                else:
                    with st.spinner("登録中…"):
                        res = call_gas("register", {"email": r_email, "password_hash": hash_pw(r_pw), "nickname": r_nick})
                    if res.get("ok"):
                        st.success("登録できました！「ログイン」タブからログインしてね 🎉")
                    else:
                        st.error(err_text(res))


if not st.session_state.user:
    auth_screen()
    st.stop()

user = st.session_state.user

# =========================================================
# 7. メイン画面
# =========================================================
hb1, hb2 = st.columns([5, 2], vertical_alignment="center")
hb1.markdown(
    '<div class="brand"><span class="dot"></span><span class="name">DEKICCHA</span>'
    '<span class="brand-sub sub">学習計画・KPT プラットフォーム</span></div>',
    unsafe_allow_html=True,
)
with hb2:
    u1, u2 = st.columns([1.5, 1], vertical_alignment="center")
    u1.markdown(f'<div class="userbar">👤 {esc(user["nickname"])} さん</div>', unsafe_allow_html=True)
    u2.button("ログアウト", key="logout_btn", on_click=logout, use_container_width=True)

tab_plan, tab_square, tab_pdf = st.tabs(["📅 マイ計画", "👥 みんなの広場", "📄 手帳PDF・印刷"])
ws = st.session_state.week_start
week_dates = [ws + timedelta(days=i) for i in range(7)]

# =========================================================
# TAB 1: マイ計画
# =========================================================
with tab_plan:
    wt = sum(day_counts(d.isoformat())[0] for d in week_dates)
    wd = sum(day_counts(d.isoformat())[1] for d in week_dates)
    wp = int(wd / wt * 100) if wt else 0
    tt, td_ = day_counts(TODAY.isoformat())
    if wt == 0:
        msg = "まずは今日の1つめを決めよう。小さくてOK。"
    elif wp >= 80:
        msg = "いいペース！この調子でいこう 🔥"
    elif wp >= 40:
        msg = "半分は見えてきた。あと一歩ずつ。"
    else:
        msg = "ゆっくりでも、一歩ずつ進んでいこう。"
    st.markdown(
        f'<div class="hero"><div style="display:flex;align-items:center;gap:16px;">'
        f'<div class="ring" style="--p:{wp}"><i>{wp}%</i></div>'
        f'<div><h3>今週の「できた」 {wd} / {wt}</h3><p>{msg}</p></div></div>'
        f'<div class="stats"><div class="stat"><b>{td_}/{tt}</b><span>今日のできた</span></div>'
        f'<div class="stat"><b>{streak()}日</b><span>🔥 連続できた</span></div></div></div>',
        unsafe_allow_html=True,
    )

    col_year, col_month, col_bi = st.columns([1.0, 1.35, 1.0], gap="medium")

    with col_year:
        with st.container(border=True):
            st.markdown('<div class="ptitle">🎯 年間目標<small>5つまで</small></div>', unsafe_allow_html=True)
            for i in range(5):
                a, b = st.columns([0.14, 0.86])
                a.markdown(f"<div style='padding-top:8px;color:#64748b;font-weight:900;'>0{i + 1}</div>", unsafe_allow_html=True)
                b.text_input("year", key=f"yg_{i}", placeholder="今年の大きな目標…", label_visibility="collapsed")

    with col_month:
        with st.container(border=True):
            st.markdown('<div class="ptitle">🌱 今月の目標 ＆ 達成後の姿<small>10個まで</small></div>', unsafe_allow_html=True)

            def month_row(i):
                a, ar, b = st.columns([1, 0.12, 1.1])
                a.text_input("goal", key=f"mg_{i}", placeholder=f"{i + 1:02d} 今月の目標", label_visibility="collapsed")
                ar.markdown("<div style='text-align:center;padding-top:8px;color:#38bdf8;font-weight:900;'>→</div>", unsafe_allow_html=True)
                b.text_input("vision", key=f"mv_{i}", placeholder="達成した後どうなりたい？", label_visibility="collapsed")

            for i in range(5):
                month_row(i)
            with st.expander("＋ 06〜10 の枠を開く"):
                for i in range(5, 10):
                    month_row(i)

    with col_bi:
        with st.container(border=True):
            st.markdown('<div class="ptitle">⚡ 直近2週間のアクション<small>15個まで</small></div>', unsafe_allow_html=True)

            def action_row(i):
                a, b = st.columns([0.12, 0.88])
                a.checkbox("done", key=f"bd_{i}", label_visibility="collapsed")
                b.text_input("action", key=f"ba_{i}", placeholder=f"{i + 1:02d} やること…", label_visibility="collapsed")

            for i in range(5):
                action_row(i)
            with st.expander("＋ 06〜15 の枠を開く"):
                for i in range(5, 15):
                    action_row(i)

    # ---- 目標の保存 ----
    gs1, gs2 = st.columns([1.2, 3], vertical_alignment="center")
    if gs1.button("💾 目標を保存する", key="save_goals_btn", use_container_width=True):
        save_goals()
    gs2.markdown(
        f'<div class="saved-note">{"最終保存 " + st.session_state.goals_saved_at if st.session_state.get("goals_saved_at") else "保存ボタンを押すとスプレッドシートに記録されます"}</div>',
        unsafe_allow_html=True,
    )

    # ---- 週ナビ ＋ 今週の記録の保存 ----
    st.markdown("&nbsp;", unsafe_allow_html=True)
    n1, n2, n3, n4, n5 = st.columns([1, 1, 1, 2.2, 2.2], vertical_alignment="center")
    n1.button("◀ 前の週", on_click=shift_week, args=(-7,), use_container_width=True)
    n2.button("今週", on_click=this_week, use_container_width=True)
    n3.button("次の週 ▶", on_click=shift_week, args=(7,), use_container_width=True)
    n4.markdown(
        f"<div style='color:#94a3b8;font-weight:700;'>{ws.year}/{md(ws)} 〜 {md(ws + timedelta(days=6))}"
        f"<span class='saved-note'>　{'最終保存 ' + st.session_state.week_saved_at if st.session_state.get('week_saved_at') else ''}</span></div>",
        unsafe_allow_html=True,
    )
    if n5.button("💾 今週の記録を保存する", key="save_week_btn", use_container_width=True):
        save_week(week_dates)

    st.markdown(
        '<div class="weekbar"><div>日付</div><div>📋 1日の予定計画</div><div>📝 1日ごとのKPT振り返り</div></div>',
        unsafe_allow_html=True,
    )
    for i, d in enumerate(week_dates):
        render_day(d, d + timedelta(days=1))

# =========================================================
# TAB 2: みんなの広場
# =========================================================
with tab_square:
    st.markdown(
        '<div class="sq-head">みんなの今日のKPTをのぞいてみよう。リアクションで「いいね」を送れます。</div>',
        unsafe_allow_html=True,
    )
    s1, s2, _ = st.columns([1.6, 1, 2])
    s1.button("📮 今日の記録を広場にシェアする", on_click=share_today, use_container_width=True)
    s2.button("🔄 広場を更新", on_click=refresh_square, use_container_width=True)

    posts = st.session_state.peer_posts
    if not posts:
        st.info("まだ投稿がありません。最初のシェアをしてみよう ✨")
    for row in range(0, len(posts), 2):
        cols = st.columns(2, gap="large")
        for j in range(2):
            idx = row + j
            if idx >= len(posts):
                break
            p = posts[idx]
            with cols[j]:
                st.markdown(peer_card_html(p, idx), unsafe_allow_html=True)
                bcols = st.columns(len(REACTS))
                for bc, (emo, label) in zip(bcols, REACTS):
                    bc.button(f"{emo} {p['reacts'][emo]} {label}", key=f"react_{idx}_{emo}",
                              on_click=react, args=(idx, emo), use_container_width=True)

# =========================================================
# TAB 3: 手帳PDF・印刷
# =========================================================
with tab_pdf:
    with st.container(border=True):
        st.markdown('<div class="ptitle">📄 見開きPDFを出力<small>目標ページ＋1週間ページ</small></div>', unsafe_allow_html=True)
        st.caption(f"出力する週：{ws.year}/{md(ws)} 〜 {md(ws + timedelta(days=6))}（「マイ計画」の週ナビで変更できます）")
        size = st.radio("用紙サイズ", ["A4", "B5"], horizontal=True, key="pdf_size")

        goals = {
            "year": [str(val(f"yg_{i}", "")) for i in range(5)],
            "month": [(str(val(f"mg_{i}", "")), str(val(f"mv_{i}", ""))) for i in range(10)],
            "actions": [(str(val(f"ba_{i}", "")), bool(val(f"bd_{i}", False))) for i in range(15)],
        }
        if st.button("🖨️ PDFをつくる", key="make_pdf_btn"):
            try:
                st.session_state.pdf_bytes = make_pdf([collect_day(d) for d in week_dates], ws, goals, size=size)
                st.session_state.pdf_name = f"dekiccha_{ws:%Y%m%d}_{size}.pdf"
            except ModuleNotFoundError:
                st.error("PDF出力に必要な reportlab が入っていません。requirements.txt に `reportlab` を追加してください。")
        if st.session_state.get("pdf_bytes"):
            st.success("できました！ダウンロードして印刷してね 🎉")
            st.download_button("⬇️ PDFをダウンロード", data=st.session_state.pdf_bytes,
                               file_name=st.session_state.pdf_name, mime="application/pdf")

st.markdown(f'<div class="saved-note" style="text-align:center;margin-top:28px">DEKICCHA UI {APP_VERSION}</div>', unsafe_allow_html=True)

# 入力値を保存（週切り替え時の消失防止）
for _k in list(st.session_state.keys()):
    if isinstance(_k, str) and _k.startswith(KEEP_PREFIXES):
        st.session_state.store[_k] = st.session_state[_k]
