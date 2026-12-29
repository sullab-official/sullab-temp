"""GitHub 저장소의 파일 읽기, 쓰기. exe와 예약 로봇이 함께 쓴다."""
import base64
import time

import httpx2

import insta
from insta import Problem

WHO = {"name": "uploader", "email": "uploader@users.noreply.github.com"}  # 개인 이메일이 공개 기록에 남지 않게 한다
NEEDS = (("/actions/secrets", "Secrets"), ("/actions", "Actions"), ("/contents/.github", "Workflows"), ("", "Contents"))


def call(conn, method, path, allow=(), **kw):
    """응답을 돌려준다. allow에 없는 실패는 Problem."""
    for wait in (1, 3, 6, 0):
        try:
            r = insta.hub(method, f"{insta.GITHUB_API}/repos/{conn['repo']}{path}", conn["token"], **kw)
        except httpx2.TransportError:
            raise Problem("GitHub에 연결할 수 없습니다. 인터넷을 확인해 주세요.")
        if r.status_code != 409 or not wait:  # 409: 다른 저장과 겹침
            break
        time.sleep(wait)
    if r.status_code < 400 or r.status_code in allow:
        return r
    if r.status_code == 401:
        raise Problem("GitHub 토큰이 만료됐거나 맞지 않습니다.")
    if r.status_code in (403, 404):
        need = next(name for start, name in NEEDS if path.startswith(start))
        raise Problem(f"GitHub 토큰에 {need} 권한(Read and write)이 없거나 저장소를 찾을 수 없습니다. 토큰 권한을 확인해 주세요.")
    raise insta.hub_refused(r.status_code)


def sha(conn, path):
    """파일이 있으면 번호, 없으면 None."""
    r = call(conn, "GET", f"/contents/{path}", allow=(404,))
    return None if r.status_code == 404 else r.json()["sha"]


def read(conn, path):
    """파일 내용. 없으면 None. 큰 파일도 읽을 수 있게 번호로 가져온다."""
    s = sha(conn, path)
    return blob(conn, s) if s else None


def blob(conn, s):
    return base64.b64decode(call(conn, "GET", f"/git/blobs/{s}").json()["content"])


def ls(conn, folder):
    """폴더 안 파일의 {이름: 번호}."""
    r = call(conn, "GET", f"/contents/{folder}", allow=(404,))
    return {} if r.status_code == 404 else {f["name"]: f["sha"] for f in r.json()}


def names(conn, folder):
    return list(ls(conn, folder))


def create(conn, path, data):
    """새 파일을 만든다. 이미 있으면 False."""
    r = call(conn, "PUT", f"/contents/{path}", allow=(422,),
             json={"message": "update", "content": base64.b64encode(data).decode(), "committer": WHO, "author": WHO})
    return r.status_code != 422


def write(conn, path, data):
    for wait in (1, 3, 0):
        body = {"message": "update", "content": base64.b64encode(data).decode(), "committer": WHO, "author": WHO}
        old = sha(conn, path)
        r = call(conn, "PUT", f"/contents/{path}", allow=(409, 422), json={**body, **({"sha": old} if old else {})})
        if r.status_code < 400:
            return
        time.sleep(wait)
    raise Problem("GitHub에 저장하지 못했습니다. 잠시 뒤 다시 시도해 주세요.")


def drop(conn, path, s):
    """번호가 s인 그 파일일 때만 지운다. 그사이 다른 것으로 바뀌었으면 그대로 둔다."""
    call(conn, "DELETE", f"/contents/{path}", allow=(404, 409, 422), json={"message": "update", "sha": s, "committer": WHO, "author": WHO})


def remove(conn, path):
    for wait in (1, 3, 0):
        old = sha(conn, path)
        if not old:
            return
        r = call(conn, "DELETE", f"/contents/{path}", allow=(404, 409, 422),
                 json={"message": "update", "sha": old, "committer": WHO, "author": WHO})
        if r.status_code < 400:
            return
        time.sleep(wait)
    raise Problem("GitHub에서 예약을 지우지 못했습니다. 잠시 뒤 다시 시도해 주세요.")
