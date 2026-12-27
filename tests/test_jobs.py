import threading
import time

import pytest

from meditation_studio.jobs import JobStore


def wait_for(store, job_id, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        st = store.status(job_id)
        if st["state"] != "running":
            return st
        time.sleep(0.01)
    raise AssertionError("job did not finish")


def test_job_reports_progress_then_result(tmp_path):
    store = JobStore(tmp_path)
    gate = threading.Event()
    reported = threading.Event()

    def fn(progress):
        progress(0.5, "halfway")
        reported.set()
        gate.wait(5)
        return {"ok": True}

    job_id = store.start("demo", fn)
    assert reported.wait(5)
    mid = store.status(job_id)
    assert mid["state"] == "running"
    assert mid["progress"] == 0.5
    assert mid["message"] == "halfway"
    assert mid["kind"] == "demo"
    assert mid["id"] == job_id
    gate.set()
    done = wait_for(store, job_id)
    assert done["state"] == "done"
    assert done["progress"] == 1.0
    assert done["result"] == {"ok": True}
    assert done["error"] is None


def test_failed_job_keeps_error(tmp_path):
    store = JobStore(tmp_path)

    def fn(progress):
        raise RuntimeError("boom")

    job_id = store.start("demo", fn)
    st = wait_for(store, job_id)
    assert st["state"] == "failed"
    assert "boom" in st["error"]
    assert st["result"] is None


def test_unknown_job_id(tmp_path):
    store = JobStore(tmp_path)
    with pytest.raises(KeyError) as exc:
        store.status("nope")
    assert "nope" in str(exc.value)


def test_status_survives_new_store(tmp_path):
    store = JobStore(tmp_path)
    job_id = store.start("demo", lambda progress: {"n": 1})
    wait_for(store, job_id)
    again = JobStore(tmp_path).status(job_id)
    assert again["state"] == "done"
    assert again["result"] == {"n": 1}


def test_unsafe_job_id_is_unknown(tmp_path):
    with pytest.raises(KeyError):
        JobStore(tmp_path).status("../etc/passwd")


def test_non_serializable_result_marks_failed(tmp_path):
    store = JobStore(tmp_path)

    def fn(progress):
        return {"path": tmp_path / "out.wav"}

    job_id = store.start("demo", fn)
    st = wait_for(store, job_id)
    assert st["state"] == "failed"
    assert "TypeError" in st["error"]
    assert st["result"] is None
