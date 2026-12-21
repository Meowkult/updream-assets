"""End-to-end transfer scenarios with a fictional in-memory service. No real account."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.name == "nt", "Uses Windows file identity and locking")
class MirrorTests(unittest.TestCase):
    def test_isolated_transfer_scenarios(self):
        with tempfile.TemporaryDirectory() as directory:
            env = {**os.environ, "UPDREAM_ASSETS_DATA": str(Path(directory) / "state")}
            env.pop("UPDREAM_API_KEY", None)
            env.pop("UPDREAM_ASSETS_HOME", None)
            p = subprocess.run(
                [sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--offline-worker"],
                cwd=directory,
                env=env,
                timeout=60,
                capture_output=True,
            )
            self.assertEqual(p.returncode, 0, p.stderr.decode("utf8", "replace")[-1500:])
            self.assertIn(b"All offline tests passed", p.stdout)


def worker():
    import copy
    import socket
    import threading
    import time
    from unittest.mock import patch

    BASE = Path.cwd()
    assert BASE / "state" == Path(os.environ["UPDREAM_ASSETS_DATA"]) and not (BASE / "state").exists()
    sys.path.insert(0, str(PACKAGE / "sync_app"))

    def deny(*a, **k):
        raise AssertionError("Offline test attempted a real external operation")

    socket.create_connection = deny
    import subprocess

    subprocess.Popen = deny
    import storage as st

    st.ROOT.mkdir(parents=True)
    st.BASE = BASE / "media"
    st.BASE.mkdir()
    st.CLI = BASE / "no-cli"
    import cloud_api as cloud
    from storage import Fault

    cloud._authorization = deny
    import remote

    remote.Client.ask = deny
    import engine
    import file_bridge as fb
    import media_transfer as mt
    import reconcile as q

    owner = "8080"
    pin = st.digest("updream-user/" + owner)
    s = dict(
        schema=st.SCHEMA,
        owner=pin,
        cloud=[],
        local=[],
        cache={},
        audio={},
        labels={},
        checked=st.stamp(),
        lastOK=st.stamp(),
        warnings=[],
        history=[],
        version="fake",
        unused={},
        accepted=[],
        changes=[],
        errors=[],
        discovered=0,
        folders={},
        fullLibrary=True,
        liveCount=0,
        **{"global": []},
    )

    class Fake:
        def __init__(self):
            self.dirs = {}
            self.items = {}
            self.payload = {}
            self.entity_bodies = {}
            self.seq = 1000
            self.commits = []
            self.fail = ""
            self.cancel = threading.Event()
            self.book = cloud.PersonalBook(self, owner, pin)

        def next(self):
            self.seq += 1
            return str(self.seq)

        def folder(self, p, n):
            assert p == "0" or p in self.dirs
            k = self.next()
            self.dirs[k] = dict(
                id=k,
                name=n,
                node_type="folder",
                parent_id=p,
                is_deleted=False,
                owner_type="user",
                owner_id=owner,
            )
            return k

        def folders(self, account):
            assert account == owner

            def branch(p):
                return [dict(v, children=branch(k)) for k, v in self.dirs.items() if v["parent_id"] == p]

            return dict(nodes=branch("0"), total=len(self.items))

        def files(self, account, offset):
            assert account == owner
            return dict(
                nodes=copy.deepcopy(list(self.items.values())[offset : offset + 50]),
                total=len(self.items),
            )

        def get(self, k):
            return copy.deepcopy(self.items[k] if k in self.items else self.dirs[k])

        def change(self, k, body):
            v = self.items[k]
            v.update(body, mtime="2025-10-22T12:33:" + str(self.seq % 60).zfill(2))
            self.seq += 1
            self.commits.append(("metadata", k))

        def entity(self, body):
            n = self.next()
            self.entity_bodies[n] = body
            return n

        def upload(self, path, sig, sha, name):
            d = path.read_bytes()
            u = "https://example.invalid/" + self.next()
            self.payload[u] = d
            return dict(url=u, mime_type=mt.mime(path), file_size=len(d))

        def node(self, ent, p, n, mt_):
            k = self.next()
            v = dict(
                id=k,
                owner_type="user",
                owner_id=owner,
                node_type="file",
                parent_id=p,
                name=n,
                file_entity_id=ent,
                mtime="2025-10-21T12:00:01",
                is_deleted=False,
                **self.entity_bodies[ent],
            )
            self.items[k] = v
            self.commits.append(("created", k))
            if self.fail == "AFTER_NODE":
                raise Fault("UNCERTAIN")
            return k

        def insert(self, p, name, d):
            u = "https://example.invalid/" + self.next()
            self.payload[u] = d
            e = self.entity(dict(url=u, mime_type=mt.mime(name), file_size=len(d)))
            return self.node(e, p, name, mt.mime(name))

        def download(self, x, p, cancel):
            content = self.payload[self.items[x["id"]]["url"]]
            p.write_bytes(content)
            return st.digest(content)

    fake = Fake()
    fb.Transport = lambda *a: fake
    q.Client = lambda _: type("OfflineClient", (), {"owner": lambda _: pin})()
    q.read_state = lambda: copy.deepcopy(s)
    cloud.PersonalBook.open = lambda *args: fake.book
    q.cli_download = fake.download
    q.stream_remote = fb.stream_remote = lambda url, cancel, **kwargs: (
        st.digest(fake.payload[url]),
        len(fake.payload[url]),
    )

    def path(rel):
        return st.BASE / rel

    def create(rel, data):
        p = path(rel)
        p.parent.mkdir(exist_ok=True, parents=True)
        p.write_bytes(data)
        now = time.time() - 7
        os.utime(p, (now, now))
        return p

    def preview():
        return q.exchange()

    def apply(plan=None):
        plan = plan or preview()
        return q.exchange(token=plan["plan"])

    def cfg():
        return fb.load(pin)

    def quiet(issues=0):
        v = preview()
        assert not v["pending"] and v["issues"] == issues, (v["actions"], v["conflicts"])

    def verify():
        assert not fb.STORE.exists()
        orig = fake.folder("0", "角色素材")
        cats = fake.folder(orig, "甲")
        other = fake.folder("0", "物品素材")
        pa = create("角色素材/甲/甲正脸.png", b"same-image")
        k = fake.insert(cats, "甲-设定原图.png", b"same-image")
        kb = fake.insert(cats, "云端.png", b"only remote")
        create("音乐素材/片段.mp3", b"new-audio")
        create("音乐素材/另一个副本.mp3", b"new-audio")
        base = len(fake.commits)
        r = preview()
        assert r["actions"] == {"bind": 1, "download": 1, "upload": 1}, r["actions"]
        assert not fb.STORE.exists() and len(fake.commits) == base
        one = apply(r)
        assert one["linked"] == 3 and one["duplicate_paths"] == 1
        assert path(cfg()["links"][kb]["rel"]).read_bytes() == b"only remote"
        assert len(fake.items) == 3
        quiet()
        print(
            "PASS preview, local-only upload, cloud-only download, two-way match, aliases and idempotence"
        )
        pa = pa.rename(pa.with_name("重命名.png"))
        assert preview()["actions"] == {"push-path": 1}
        apply()
        assert fake.items[k]["name"] == "重命名.png"
        quiet()
        moved = path("物品素材/重命名.png")
        moved.parent.mkdir()
        pa.rename(moved)
        pa = moved
        apply()
        assert fake.items[k]["parent_id"] == other
        quiet()
        fake.change(k, {"name": "云端新名.png"})
        assert preview()["actions"] == {"pull-path": 1}
        apply()
        pa = path("物品素材/云端新名.png")
        assert pa.read_bytes() == b"same-image"
        quiet()
        fake.change(k, {"parent_id": cats})
        apply()
        pa = path("Updream云端/" + "角色素材" + "/甲/云端新名.png")
        assert pa.exists() and pa.read_bytes() == b"same-image"
        quiet()
        print("PASS local and remote rename/move and stable replan")
        fake.change(k, {"name": "变动.png"})
        future = preview()
        pa2 = pa.rename(pa.with_name("不同名.png"))
        try:
            apply(future)
            raise AssertionError("stale transfer should fail")
        except Fault as e:
            assert e.code == "PLAN_CHANGED", e
        assert preview()["conflicts"][0]["reason"] == "BOTH_CHANGED"
        quiet(1)
        pa2.rename(pa)
        apply()
        pa = pa.with_name("变动.png")
        assert pa.exists()
        fake.change(k, {"name": "云端.png"})
        assert preview()["conflicts"][0]["reason"] == "DUPLICATE"
        fake.change(k, {"name": "变动.png"})
        apply()
        original = pa.read_bytes()
        pa.unlink()
        quiet(1)
        assert k in fake.items
        pa = create(pa.relative_to(st.BASE), original)
        apply()
        quiet()
        missing = fake.items.pop(k)
        quiet(1)
        assert pa.is_file()
        fake.items[k] = missing
        quiet()
        print("PASS version lock, simultaneous edits, collision, no delete propagation")
        fake.fail = "AFTER_NODE"
        create("背景素材/新背景.png", b"picture-2")
        try:
            apply()
            raise AssertionError("uncertain operation was repeated")
        except Fault as e:
            assert e.code == "UNCERTAIN", e
        fake.fail = ""
        n = len(fake.items)
        assert len(cfg()["tasks"]) == 1
        plan = q.review_pending()
        assert plan["changes"][0]["action"] == "confirmed"
        q.review_pending(plan["plan"])
        quiet()
        assert len(fake.items) == n and not cfg()["tasks"]
        print("PASS interrupted write resolved by exact id and entity with no replay")
        pa = create(pa.relative_to(st.BASE), b"edited image local")
        assert preview()["actions"] == {"push-version": 1}
        apply()
        quiet()
        assert pa.read_bytes() == b"edited image local" and len(fake.items) == n + 1
        rec = fake.items[kb]
        oldpath = path(cfg()["links"][kb]["rel"])
        obj = "https://example.invalid/" + fake.next()
        fake.payload[obj] = b"new online version"
        rec["url"] = obj
        rec["file_entity_id"] = fake.next()
        rec["file_size"] = len(fake.payload[obj])
        assert preview()["actions"] == {"pull-version": 1}
        apply()
        quiet()
        assert (
            oldpath.read_bytes() == b"only remote"
            and path(cfg()["links"][kb]["rel"]).read_bytes() == b"new online version"
        )
        print("PASS content update in each direction keeps both versions")
        for rel in (
            "../outside.png",
            "a/../up.png",
            "" + "Q" + ":/wrong.png",
            "dir/aux.png",
            "dir/1:A.png",
            "/absolute",
            "d\\\\evil",
            "dir/.hidden.png",
        ):
            try:
                fb.safe_path(st.BASE, rel)
                raise AssertionError("path escape")
            except Fault:
                pass
        with patch.dict(mt.LIMIT, {"audio": 1}):
            test = create("音乐素材/超过上限.mp3", b"123456789")
            p = preview()
            assert str(test.relative_to(st.BASE).as_posix()) in p["skipped"]
        test.unlink()
        with patch.object(q, "read_state", lambda: {**s, "owner": st.digest("different")}):
            try:
                preview()
                raise AssertionError("wrong owner")
            except Fault as e:
                assert e.code == "WRONG_OWNER"
        fake.fail = ""
        quiet()
        assert q.enable(True)["enabled"] and q.exchange(automatic=True)["last"]["complete"]
        assert not q.enable(False)["enabled"] and q.exchange(automatic=True) is None
        print("PASS path isolation, size checks, owner pinning, pause/enable")
        # A paired file and a new copy. Removing the original must not rename the matching cloud row.
        basefile = path(cfg()["links"][kb]["rel"])
        side = create("物品素材/另一个不同编号的副本.png", basefile.read_bytes())
        r = preview()
        assert not r["pending"] and len(r["duplicates"]) == 2
        apply(r)
        assert q.inspect_config()["duplicate_paths"] == 2
        outside = BASE / "shelved"
        basefile.rename(outside)
        t = preview()
        assert not t["pending"] and t["conflicts"][0]["reason"] == "AMBIGUOUS", t["actions"]
        outside.rename(basefile)
        side.unlink()
        apply()
        quiet()
        assert q.inspect_config()["duplicate_paths"] == 1
        os.utime(basefile, (time.time() - 10, time.time() - 10))
        apply()
        data = basefile.read_bytes()
        stat = basefile.stat()
        basefile.write_bytes(b"A" * len(data))
        os.utime(basefile, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        assert preview()["actions"] == {"push-version": 1}
        basefile.write_bytes(b"")
        assert [i["reason"] for i in preview()["conflicts"]] == ["EMPTY_FILE"]
        basefile.write_bytes(data)
        os.utime(basefile, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        quiet()
        print("PASS duplicate added later, orphan held, empty file, same time and length content change")
        rk = fake.insert("0", "根目录新增.png", b"at root")
        assert preview()["actions"] == {"download": 1}
        apply()
        quiet()
        rfile = path(cfg()["links"][rk]["rel"])
        assert rfile.is_file()
        ak = fake.insert(cats, "第二份云端.png", b"at root")
        v = preview()
        assert v["actions"] == {"alias": 1} and v["changes"][0]["paired"] and v["changes"][0]["source"]
        oldrow = fake.items.pop(rk)
        v = preview()
        assert "alias" not in v["actions"] and v["issues"] == 1
        fake.items[rk] = oldrow
        apply()
        quiet()
        fake.change(ak, {"name": "同一文件的另一条记录.png"})
        assert preview()["actions"] == {"alias": 1}
        apply()
        quiet()
        assert cfg()["aliases"][ak]["file"]["name"] == fake.items[ak]["name"]
        q.enable(True)
        keep = fake.items
        fake.items = {}
        v = preview()
        assert v["blocked"] and v["plan"] is None and v["issues"] == len(cfg()["links"])
        try:
            q.exchange(automatic=True)
            raise AssertionError("Unexpected success on empty remote")
        except Fault as e:
            assert e.code == "PARTIAL"
        fake.items = keep
        quiet()
        print(
            "PASS root assets, alias identity and updates, vanished primary, all-empty read-only protection"
        )
        # Test a network interruption during a revision after the server has already created the file.
        basefile = create(basefile.relative_to(st.BASE), b"local update just before a disconnect")
        before = len(fake.items)
        fake.fail = "AFTER_NODE"
        assert preview()["actions"] == {"push-version": 1}
        try:
            apply()
            raise AssertionError("ambiguous version commit was not held")
        except Fault as e:
            assert e.code == "UNCERTAIN"
        fake.fail = ""
        assert len(fake.items) == before + 1 and len(cfg()["tasks"]) == 1
        a = q.exchange(automatic=True)
        assert not a["pending"] and len(fake.items) == before + 1
        assert path(cfg()["links"][kb]["rel"]).read_bytes() == data and basefile.read_bytes() != data
        quiet()
        print(
            "PASS interrupted revision and conservative recovery of both versions without a second upload"
        )
        import importlib.util

        spec = importlib.util.spec_from_file_location("test_tool", PACKAGE / "scripts" / "assets.py")
        tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tool)
        tool.filesync = q
        tool.st = st
        tool.engine = engine
        tool.api = cloud
        tool.snapshot = lambda: copy.deepcopy(s)
        tool.publish = lambda: None

        def command(*args):
            with patch.object(sys, "argv", ["assets.py", *args]):
                return tool.dispatch(tool.arguments())

        assert command("file-status")["linked"] == len(cfg()["links"])
        assert not command("mirror")["pending"]
        dups = command("mirror", "--limit", "1")
        assert dups["duplicates"]["total"] == 1 and len(dups["duplicates"]["items"]) == 1
        assert not command("mirror", "--offset", "1")["duplicates"]["items"]
        # Preview for a harmless fixture change then apply through the public interface.
        create("物品素材/独立样品.png", b"a test asset")
        first = command("mirror")
        assert first["pending"] == 1 and first["items"][0]["op"] == "upload"
        with patch.object(engine, "run", lambda *a, **kw: {"warnings": []}):
            outcome = command("mirror", "--apply", first["plan"])
            assert outcome["complete"] and outcome["files"]["last"]["counts"] == {"upload": 1}
        quiet()
        assert (
            command("sync-mode", "metadata")["enabled"] == False
            and command("sync-mode", "two-way")["enabled"] == True
        )
        assert not command("reconcile")["writes"]
        print(
            "PASS skill file-status, mirror, apply, detail pagination, sync-mode and reconcile commands"
        )
        create("物品素材/同一时刻上传.png", b"another writer has this file")
        builtin = fake.upload

        def race(path, sig, sha, name):
            body = builtin(path, sig, sha, name)
            fake.insert(other, name, path.read_bytes())
            return body

        n = len(fake.items)
        with patch.object(fake, "upload", race):
            try:
                apply()
                raise AssertionError("Simultaneous edit should invalidate upload")
            except Fault as e:
                assert e.code == "PLAN_CHANGED"
        assert len(fake.items) == n + 1 and len(cfg()["tasks"]) == 1
        p = preview()
        assert not p["pending"] and p["issues"] == 1
        res = q.review_pending()
        assert len(res["changes"]) == 1 and res["changes"][0]["action"] == "release"
        q.review_pending(res["plan"])
        assert preview()["actions"] == {"bind": 1}
        apply()
        quiet()
        assert len(fake.items) == n + 1
        print("PASS concurrent upload race, release of local hold, bind without replay")
        print("All offline tests passed; no credentials and no external calls.")

    verify()


if __name__ == "__main__":
    if sys.argv[1:] == ["--offline-worker"]:
        worker()
    else:
        unittest.main()
