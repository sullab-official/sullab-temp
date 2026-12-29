"""인스타 공식 API(통합 로그인, 예전 Instagram 로그인)와, 사진을 잠깐 공개해 둘 GitHub 저장소.

인스타 API는 사진 파일을 직접 받지 않고 공개 주소만 받는다. 그래서 게시하는 동안만 GitHub에 올리고 끝나면 지운다.
"""
import base64
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import httpx2

INSTA_URL, LOGIN_URL = "https://graph.facebook.com/v27.0", "https://graph.instagram.com/v27.0"  # 통합 로그인, 예전 방식
PUBLISH = {"unified": "instagram_content_publish", "login": "instagram_business_content_publish"}
INSTA_HOST = r"https://graph\.(facebook|instagram)\.com/v\d+\.\d+"  # 토큰을 다른 서버로 보내지 않게 막는다
GITHUB_API, GITHUB_RAW = "https://api.github.com", "https://raw.githubusercontent.com"
HUB_WAITS = (1, 3, 8)  # GitHub가 잠깐 멈췄을 때 다시 해 보는 간격(초)
WAITS = (1, 1, 2, 3, 5, 10, 20, 30, 60, 60, 60)
REEL_WAITS = (5, 5, 10, 10, 20, 30, 30) + (60,) * 12  # 영상은 처리가 길다(약 15분까지)
RUPLOAD_URL = "https://rupload.facebook.com/ig-api-upload"  # 릴스 영상을 직접 받는 곳(두 로그인 방식 같음)


class Problem(Exception):
    """사용자에게 그대로 보여줄 오류."""


class NoRight(Problem):
    """토큰에 게시 권한이 없다."""


class Unsure(Exception):
    """게시됐는지 알 수 없는 상태. 다시 올리면 중복될 수 있다."""


def each(fn, items, workers=4):
    """여러 장을 동시에 처리하고, 결과는 넣은 순서대로 돌려준다."""
    items = list(items)
    if len(items) < 2:
        return [fn(x) for x in items]
    with ThreadPoolExecutor(workers) as pool:
        return list(pool.map(fn, items))


def http(method, url, token=None, **kw):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return httpx2.request(method, url, headers=headers, timeout=60, **kw)


# ---------- 인스타 ----------
def insta(conn, method, path, **kw):
    try:
        r = http(method, f"{conn['url']}/{path}", conn["token"], **kw)
    except httpx2.TransportError:
        raise Problem("인스타그램 서버에 연결할 수 없습니다. 인터넷을 확인해 주세요.")
    try:
        data = r.json()
    except ValueError:
        data = {}
    if r.status_code >= 400 or "error" in data:
        err = data.get("error") or {}
        if err.get("code") == 190:
            raise Problem("인스타 토큰이 만료됐거나 맞지 않습니다. 연동 설정에서 새 토큰을 넣어 주세요.")
        if err.get("code") in (10, 200):
            raise NoRight(f"토큰에 게시 권한이 없습니다. {PUBLISH[conn.get('via', 'login')]} 권한을 켜고 토큰을 다시 만들어 주세요.")
        if err.get("code") in (4, 9, 17, 613):
            raise Problem("인스타 사용 한도에 걸렸습니다. 시간을 두고 다시 시도해 주세요.")
        raise Problem(f"인스타그램이 요청을 거절했습니다: {err.get('error_user_msg') or err.get('message') or r.status_code}")
    return data


def insta_url(via, address):
    """토큰 종류에 맞는 공식 주소. 칸에 다른 방식의 주소가 남아 있으면 맞는 쪽으로 바꾼다."""
    if address and not re.fullmatch(INSTA_HOST, address):
        raise Problem(f"인스타 주소는 {INSTA_URL} 같은 공식 주소만 쓸 수 있습니다.")
    base = INSTA_URL if via == "unified" else LOGIN_URL
    return address if address.rpartition("/")[0] == base.rpartition("/")[0] else base


def insta_connect(token, address=""):
    """토큰이 IG로 시작하면 예전 Instagram 로그인, 아니면 통합 로그인(Unified login)이다."""
    via = "login" if token.startswith("IG") else "unified"
    conn = {"token": token, "url": insta_url(via, address), "via": via}
    if via == "login":
        me = insta(conn, "GET", "me", params={"fields": "user_id,username,account_type"})
        if "user_id" not in me:
            raise Problem("계정 정보를 읽지 못했습니다. instagram_business_basic 권한이 있는 토큰인지 확인해 주세요.")
        user, name, kind, expires = me["user_id"], me.get("username", ""), me.get("account_type", ""), None
    else:
        found = insta(conn, "GET", "me/assigned_instagram_accounts", params={"fields": "id,username"}).get("data") or []
        if not found:
            raise Problem("이 토큰에 연결된 인스타 계정이 없습니다. 토큰을 만들 때 인스타 계정을 골랐는지 확인해 주세요.")
        if len(found) > 1:
            names = ", ".join("@" + a.get("username", a["id"]) for a in found)
            raise Problem(f"이 토큰에 인스타 계정이 {len(found)}개 들어 있습니다({names}). 올릴 계정 하나만 골라 토큰을 다시 만들어 주세요.")
        user, name, kind, expires = found[0]["id"], found[0].get("username", ""), "", token_info(conn)
    new = {**conn, "user_id": str(user), "username": name, "type": kind, "renewed": datetime.now().isoformat(), "expires": expires}
    return {**new, **insta_right(new)}


def insta_right(conn):
    """아무것도 올리지 않고 게시 권한과 최근 24시간 게시 수를 본다. 게시 한도 조회에는 게시 권한이 필요하다.
    권한이 없으면 NoRight, 다른 이유로 못 봤으면 can이 None."""
    try:
        seen = insta(conn, "GET", f"{conn['user_id']}/content_publishing_limit", params={"fields": "quota_usage,config"}).get("data") or []
    except NoRight:
        raise
    except Problem:
        seen = []
    if not seen:
        return {"can": None, "used": None, "quota": None}
    return {"can": True, "used": seen[0].get("quota_usage"), "quota": (seen[0].get("config") or {}).get("quota_total")}


def token_info(conn):
    """통합 로그인 토큰의 기한: 날짜, "never", 알 수 없으면 None. 게시 권한이 없으면 미리 알린다."""
    try:
        info = insta(conn, "GET", "debug_token", params={"input_token": conn["token"]}).get("data") or {}
    except Problem:
        return None  # 확인용일 뿐이라 안 되면 넘어간다
    if info.get("scopes") and PUBLISH["unified"] not in info["scopes"]:
        raise Problem(f"토큰에 게시 권한이 없습니다. {PUBLISH['unified']} 권한을 켜고 토큰을 다시 만들어 주세요.")
    at = info.get("expires_at")
    return None if at is None else datetime.fromtimestamp(at).isoformat() if at else "never"


def insta_alive(conn):
    """아무것도 올리지 않고 토큰이 살아 있고 게시할 수 있는지 본다."""
    insta(conn, "GET", conn["user_id"] if conn.get("via") == "unified" else "me", params={"fields": "username"})
    insta_right(conn)


def insta_renew(conn):
    """예전 방식의 60일짜리 토큰을 연장한다. 만든 지 24시간이 지나야 해서 하루에 한 번만 시도한다."""
    if conn.get("via") == "unified":
        return None  # 통합 로그인 토큰은 연장하는 방식이 아니다
    if datetime.now() - datetime.fromisoformat(conn["renewed"]) < timedelta(hours=25):
        return None
    try:
        r = http("GET", re.sub(r"/v[\d.]+$", "", conn["url"]) + "/refresh_access_token",
                 params={"grant_type": "ig_refresh_token", "access_token": conn["token"]})
        data = r.json()
    except (httpx2.TransportError, ValueError):
        return None
    if r.status_code != 200 or "access_token" not in data:
        return None
    now = datetime.now()
    return {**conn, "token": data["access_token"], "renewed": now.isoformat(),
            "expires": (now + timedelta(seconds=int(data.get("expires_in", 5184000)))).isoformat()}


def wait_ready(conn, container, waits=None, what="사진"):
    for s in waits or WAITS:
        state = insta(conn, "GET", container, params={"fields": "status_code,status"})
        if state.get("status_code") == "FINISHED":
            return
        if state.get("status_code") in ("ERROR", "EXPIRED"):
            raise Problem(f"인스타그램이 {what}을 처리하지 못했습니다: {state.get('status', '')}")
        time.sleep(s)
    raise Problem(f"인스타그램이 {what}을 처리하는 데 너무 오래 걸립니다. 게시되지 않았으니 나중에 다시 시도해 주세요.")


def publish(conn, urls, caption, ai, before_publish):
    """게시하고 (id, 링크)를 돌려준다. before_publish는 되돌릴 수 없는 단계 직전에 부른다."""
    user, flag = conn["user_id"], ({"is_ai_generated": "true"} if ai else {})
    if len(urls) == 1:
        top = insta(conn, "POST", f"{user}/media", data={"image_url": urls[0], "caption": caption, **flag})["id"]
    else:
        kids = each(lambda u: insta(conn, "POST", f"{user}/media", data={"image_url": u, "is_carousel_item": "true"})["id"], urls)
        each(lambda k: wait_ready(conn, k), kids)
        top = insta(conn, "POST", f"{user}/media",
                    data={"media_type": "CAROUSEL", "children": ",".join(kids), "caption": caption, **flag})["id"]
    wait_ready(conn, top)
    return _publish(conn, top, before_publish)


def publish_reel(conn, video, caption, ai, before_publish):
    """릴스 하나를 게시하고 (id, 링크)를 돌려준다. video는 영상 바이트. 공개 주소 없이 인스타 업로드 서버로 바로 보낸다."""
    user, flag = conn["user_id"], ({"is_ai_generated": "true"} if ai else {})
    top = insta(conn, "POST", f"{user}/media", data={"media_type": "REELS", "upload_type": "resumable", "caption": caption, **flag})["id"]
    version = conn["url"].rstrip("/").rsplit("/", 1)[-1]
    try:
        r = httpx2.request("POST", f"{RUPLOAD_URL}/{version}/{top}", content=video, timeout=600,
                           headers={"Authorization": f"OAuth {conn['token']}", "offset": "0", "file_size": str(len(video))})
    except httpx2.TransportError:
        raise Problem("인스타그램에 영상을 보내지 못했습니다. 인터넷을 확인해 주세요.")
    try:
        data = r.json()
    except ValueError:
        data = {}
    if r.status_code >= 400 or not data.get("success"):
        why = (data.get("debug_info") or {}).get("message") or r.status_code
        raise Problem(f"인스타그램이 영상을 받지 않았습니다: {why}")
    wait_ready(conn, top, REEL_WAITS, "영상")
    return _publish(conn, top, before_publish)


def _publish(conn, top, before_publish):
    """준비된 container를 게시한다. 답을 못 받으면 실제로 올라갔는지 확인한다."""
    user = conn["user_id"]
    before_publish()
    media, failure = None, None
    try:
        media = insta(conn, "POST", f"{user}/media_publish", data={"creation_id": top})["id"]
    except Problem as e:
        failure = e
    if failure:  # 답을 못 받았어도 실제로는 올라갔을 수 있다
        try:
            state = insta(conn, "GET", top, params={"fields": "status_code"}).get("status_code")
        except Problem:
            raise Unsure
        if state == "FINISHED":
            raise failure
        if state != "PUBLISHED":
            raise Unsure
    link = ""
    if media:
        try:
            link = insta(conn, "GET", media, params={"fields": "permalink"}).get("permalink", "")
        except Problem:
            pass
    return media, link


# ---------- GitHub ----------
def hub(method, url, token, **kw):
    """GitHub에 요청한다. 서버가 잠깐 멈춘 것(5xx)이면 몇 번 다시 해 본다. 인스타 요청에는 쓰지 않는다(중복 게시 위험)."""
    for wait in (*HUB_WAITS, None):
        r = http(method, url, token, **kw)
        if r.status_code < 500 or wait is None:
            return r
        time.sleep(wait)


def hub_refused(code):
    if code >= 500:
        return Problem(f"GitHub가 잠시 응답하지 않습니다 ({code}). 토큰 문제는 아니니 1~2분 뒤에 다시 시도해 주세요.")
    return Problem(f"GitHub가 요청을 거절했습니다 ({code}).")


def github(conn, method, path, **kw):
    try:
        r = hub(method, f"{GITHUB_API}/repos/{conn['repo']}{path}", conn["token"], **kw)
    except httpx2.TransportError:
        raise Problem("GitHub에 연결할 수 없습니다. 인터넷을 확인해 주세요.")
    if r.status_code == 401:
        raise Problem("GitHub 토큰이 만료됐거나 맞지 않습니다.")
    if r.status_code == 409:
        raise Problem("GitHub 저장소가 비어 있습니다. 저장소를 만들 때 'Add a README file'을 켜 주세요.")
    if r.status_code in (403, 404):
        raise Problem("GitHub 저장소를 찾을 수 없거나 쓰기 권한이 없습니다. 주소와 토큰의 Contents 권한(Read and write)을 확인해 주세요.")
    if r.status_code >= 400:
        raise hub_refused(r.status_code)
    return r.json() if r.content else {}


def github_connect(token, repo):
    conn = {"token": token, "repo": repo}
    if github(conn, "GET", "").get("private"):
        raise Problem("비공개 저장소입니다. 인스타그램이 사진을 가져갈 수 있게 공개(Public) 저장소를 쓰세요.")
    github(conn, "POST", "/git/blobs", json={"content": "ok", "encoding": "utf-8"})  # 쓰기 권한 확인
    return {**conn, "expires": github_expiry(conn)}


def github_expiry(conn):
    """토큰 만료일(YYYY-MM-DD). 기한이 없거나 알 수 없으면 빈 글자."""
    try:
        r = hub("GET", f"{GITHUB_API}/repos/{conn['repo']}", conn["token"])
    except httpx2.TransportError:
        return conn.get("expires", "")
    if r.status_code != 200:
        return conn.get("expires", "")
    m = re.match(r"\d{4}-\d\d-\d\d", r.headers.get("github-authentication-token-expiration", ""))
    return m[0] if m else ""


def host(conn, images, branch):
    """다른 이력과 이어지지 않는 임시 가지에 올리고 공개 주소들을 돌려준다."""
    shas = each(lambda b: github(conn, "POST", "/git/blobs", json={"content": base64.b64encode(b).decode(), "encoding": "base64"})["sha"], images)
    tree = [{"path": f"{n:02}.jpg", "mode": "100644", "type": "blob", "sha": s} for n, s in enumerate(shas, 1)]
    tree_sha = github(conn, "POST", "/git/trees", json={"tree": tree})["sha"]
    commit = github(conn, "POST", "/git/commits", json={"message": "temp", "tree": tree_sha, "parents": [],
                    "author": {"name": "uploader", "email": "uploader@users.noreply.github.com"}})["sha"]
    github(conn, "POST", "/git/refs", json={"ref": f"refs/heads/{branch}", "sha": commit})
    urls = [f"{GITHUB_RAW}/{conn['repo']}/{commit}/{t['path']}" for t in tree]
    each(_open, urls)
    return urls


def _open(url):
    """공개 주소가 열릴 때까지 기다린다."""
    for wait in (1, 2, 4, 8, 0):
        try:
            r = http("GET", url)
            if r.status_code == 200 and r.headers.get("content-type", "").startswith("image/"):
                return
        except httpx2.TransportError:
            pass
        time.sleep(wait)
    raise Problem("올린 사진의 공개 주소가 열리지 않습니다. 잠시 뒤 다시 시도해 주세요.")


def unhost(conn, branch):
    """지웠거나 원래 없으면 True."""
    try:
        r = hub("DELETE", f"{GITHUB_API}/repos/{conn['repo']}/git/refs/heads/{branch}", conn["token"])
    except httpx2.TransportError:
        return False
    return r.status_code in (204, 422)  # 422: 이미 없는 가지
