"""GitHub에서 도는 예약 로봇. 시간이 된 게시물을 풀어서 인스타에 올린다.

기록이 공개되므로 캡션, 토큰, 오류 원문은 출력하지 않는다.
중복 게시를 막는 순서: 올리기 직전에 state 표시를 먼저 만들고, 표시만 있고 결과가 없으면 다시 올리지 않는다.
"""
import base64
import io
import json
import os
import sys
import time
import uuid
import zipfile

from nacl.secret import SecretBox

import insta
import repo
from insta import Problem, Unsure

AHEAD = 40 * 60      # 이 시간 안에 올릴 것은 기다렸다가 제시간에 올린다
LATE = 3 * 60 * 60   # 이보다 늦었으면 올리지 않고 물어본다


class Canceled(Exception):
    pass


def pending(conn):
    return sorted(n[:-4] for n in repo.names(conn, "queue") if n.endswith(".bin"))


def finish(conn, name, status, **more):
    repo.write(conn, f"state/{name}.json", json.dumps({"status": status, **more}, ensure_ascii=False).encode())
    repo.remove(conn, f"queue/{name}.bin")
    print(name, status)


def unpack(key, name, blob):
    box = zipfile.ZipFile(io.BytesIO(SecretBox(key).decrypt(blob)))
    meta = json.loads(box.read("meta.json"))
    if meta["name"] != name:
        raise ValueError
    if meta.get("video"):  # 릴스: 영상 하나
        return meta, [box.read("video.mp4")]
    return meta, [box.read(f"{n:02}.jpg") for n in range(1, meta["count"] + 1)]


def post(conn, ig, key, name):
    at = int(name.split("-")[0])
    old = repo.read(conn, f"state/{name}.json")
    if old:  # 지난번에 올리다가 끊겼다
        status = json.loads(old)["status"]
        return finish(conn, name, "unsure") if status == "publishing" else repo.remove(conn, f"queue/{name}.bin")
    if time.time() > at + LATE:
        return finish(conn, name, "missed")
    try:
        meta, images = unpack(key, name, repo.read(conn, f"queue/{name}.bin"))
    except Exception:
        return finish(conn, name, "failed", why="예약 내용을 열지 못했습니다. 다시 예약해 주세요.")
    time.sleep(max(0, at - time.time()))
    marked = False

    def last_step():
        nonlocal marked
        if not repo.sha(conn, f"queue/{name}.bin"):
            raise Canceled
        if not repo.create(conn, f"state/{name}.json", b'{"status": "publishing"}'):
            raise Unsure
        marked = True
        if not repo.sha(conn, f"queue/{name}.bin"):  # 표시하는 사이에 취소했는지 한 번 더 본다
            raise Canceled

    for wait in (30, 90, 0):
        if not repo.sha(conn, f"queue/{name}.bin"):
            return print(name, "canceled")
        branch = None if meta.get("video") else "robot-" + uuid.uuid4().hex[:12]  # 릴스는 공개 주소 없이 바로 보낸다
        try:
            if branch:
                _, link = insta.publish(ig, insta.host(conn, images, branch), meta["caption"], meta["ai"], last_step)
            else:
                _, link = insta.publish_reel(ig, images[0], meta["caption"], meta["ai"], last_step)
            return finish(conn, name, "posted", link=link, at=int(time.time()))
        except Canceled:
            return finish(conn, name, "canceled") if marked else print(name, "canceled")
        except Unsure:
            return finish(conn, name, "unsure")
        except Problem as e:
            if marked or not wait:
                return finish(conn, name, "failed", why=str(e))
        finally:
            if branch:
                insta.unhost(conn, branch)
        time.sleep(wait)


def switch(conn, on):
    repo.call(conn, "PUT", f"/actions/workflows/post.yml/{'enable' if on else 'disable'}")


def main():
    conn = {"repo": os.environ["GITHUB_REPOSITORY"], "token": os.environ["GH_TOKEN"]}
    check = os.environ.get("CHECK")
    try:
        ig, key = json.loads(os.environ["INSTA_CONN"]), base64.b64decode(os.environ["QUEUE_KEY"])
        SecretBox(key)
        if check:  # exe가 '예약 켜기'에서 부르는 점검. 아무것도 올리지 않는다
            insta.insta_alive(ig)
    except Exception as e:
        if check:
            why = str(e) if isinstance(e, Problem) else "로봇에 저장된 연결 정보를 읽지 못했습니다."
            repo.write(conn, "state/check.json", json.dumps({"id": check, "ok": False, "why": why}, ensure_ascii=False).encode())
        raise
    if check:
        return repo.write(conn, "state/check.json", json.dumps({"id": check, "ok": True}).encode())
    for ref in repo.call(conn, "GET", "/git/matching-refs/heads/robot-").json():  # 지난번에 못 지운 임시 사진
        insta.unhost(conn, ref["ref"].removeprefix("refs/heads/"))
    started = time.time()
    while time.time() - started < 4 * 60 * 60:
        due = [n for n in pending(conn) if int(n.split("-")[0]) <= time.time() + AHEAD]
        if not due:
            break
        left = int(due[0].split("-")[0]) - time.time()
        if left > 0:  # 기다리는 동안 '바로 게시'가 들어오면 그것부터 올리게 짧게 쉬고 다시 본다
            time.sleep(min(30, left))
            continue
        post(conn, ig, key, due[0])
    if not pending(conn):  # 예약이 없으면 쉰다. 쉬는 사이에 새 예약이 들어왔으면 다시 켠다
        switch(conn, False)
        if pending(conn):
            switch(conn, True)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("실패:", type(e).__name__, str(e) if isinstance(e, Problem) else "")
        sys.exit(1)
