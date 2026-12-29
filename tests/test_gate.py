"""One run per store at a time, and what one run learns the next one keeps to."""

import subprocess
import sys

import httpx
import pytest

from catalogue.core.fetcher import Fetcher, RunStopped, StoreBlocked, StoreBusy
from catalogue.core.gate import HostGate

PAGE = "https://shop.test/a"


class Time:
    def __init__(self):
        self.t, self.sleeps = 1_000_000.0, []

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        self.sleeps.append(round(seconds, 1))
        self.t += seconds


def fetcher(folder, time, *answers, delay=20.0, **more):
    left = list(answers)
    reply = lambda r: left.pop(0) if left else httpx.Response(200, text="ok")  # noqa: E731
    return Fetcher(
        user_agent="t", delay_seconds=delay, respect_robots=False, gate_dir=folder, max_retries=3,
        transport=httpx.MockTransport(reply), clock=time, wall=time, **{"sleep": time.sleep, **more},
    )  # fmt: skip


def test_a_second_run_is_refused_before_it_asks_anything_and_may_start_afterwards(tmp_path):
    time = Time()
    first, second = fetcher(tmp_path, time), fetcher(tmp_path, time)
    first.get(PAGE)
    with pytest.raises(StoreBusy, match="another run"):
        second.get(PAGE)
    assert second.requests_made == 0
    second.get("https://other.test/a")  # another store is free
    first.close()
    second.get(PAGE)
    second.close()


def test_the_lock_holds_between_processes_and_goes_with_a_process_that_dies(tmp_path):
    code = (
        "import sys, pathlib; from catalogue.core.gate import HostGate; "
        "g = HostGate(pathlib.Path(sys.argv[1]), 'shop.test'); print(g.acquire(), flush=True); "
        "sys.stdin.read()"
    )
    with subprocess.Popen(
        [sys.executable, "-c", code, str(tmp_path)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    ) as other:  # fmt: skip
        assert other.stdout.readline().strip() == "True"
        gate = HostGate(tmp_path, "shop.test")
        assert gate.acquire() is False
        other.kill()
        other.wait()
    assert gate.acquire() is True
    gate.release()


def test_the_pause_is_kept_between_two_runs(tmp_path):
    time = Time()
    with fetcher(tmp_path, time) as one:
        one.get(PAGE)
    time.t += 5
    with fetcher(tmp_path, time) as two:
        two.get(PAGE)
    assert time.sleeps == [15.0]


def test_retry_after_is_obeyed_by_the_next_run_too(tmp_path):
    time = Time()
    with fetcher(tmp_path, time, httpx.Response(429, headers={"retry-after": "7200"})) as one:
        with pytest.raises(StoreBlocked, match="stay away for 7200 s"):
            one.get(PAGE)
    time.t += 7000
    with fetcher(tmp_path, time) as two:
        with pytest.raises(StoreBlocked, match="left alone until"):
            two.get(PAGE)
        assert two.requests_made == 0
    time.t += 300
    with fetcher(tmp_path, time) as three:
        three.get(PAGE)


@pytest.mark.parametrize("status", [429, 503])
def test_a_short_pause_is_kept_by_a_run_that_starts_in_it(tmp_path, status):
    """Stop, and at once a new run: the store asked for 100 seconds, so the new run waits for what is left of them."""
    time, stop = Time(), []

    def sleep(seconds):
        time.sleep(seconds)
        stop.append(True)  # a person presses Stop during the pause

    answer = httpx.Response(status, headers={"retry-after": "100"})
    with fetcher(tmp_path, time, answer, sleep=sleep, stop=lambda: bool(stop)) as one:
        with pytest.raises(RunStopped):
            one.get(PAGE)
    began = time.sleeps[:]
    with fetcher(tmp_path, time) as two:
        two.get(PAGE)
    assert sum(began) + sum(time.sleeps[len(began) :]) == 100.0


def test_retry_after_may_be_a_date_and_counts_for_a_busy_server_too(tmp_path):
    time = Time()  # 1970-01-12 13:46:40
    when = {"retry-after": "Mon, 12 Jan 1970 13:47:40 GMT"}
    with fetcher(tmp_path, time, httpx.Response(503, headers=when), delay=0) as one:
        one.get(PAGE)
    assert time.sleeps == [60.0]
    with fetcher(tmp_path / "b", time, httpx.Response(503, headers={"retry-after": "900"})) as two:
        with pytest.raises(StoreBlocked, match="900 s"):
            two.get(PAGE)


def test_three_refusals_rest_the_store_for_an_hour(tmp_path):
    time = Time()
    with fetcher(tmp_path, time, *[httpx.Response(429)] * 3) as one:
        with pytest.raises(StoreBlocked, match="refused 3"):
            one.get(PAGE)
    time.t += 3500
    with fetcher(tmp_path, time) as two:
        with pytest.raises(StoreBlocked, match="left alone"):
            two.get(PAGE)


def test_after_one_refusal_the_rest_of_the_run_is_slower(tmp_path):
    time = Time()
    with fetcher(tmp_path, time, httpx.Response(429)) as one:
        one.get(PAGE)
        time.sleeps.clear()
        one.get(PAGE)
        assert time.sleeps == [40.0]


def test_a_spoiled_state_file_stops_nobody(tmp_path):
    (tmp_path / "shop.test.json").write_text("{oops")
    with fetcher(tmp_path, Time()) as one:
        one.get(PAGE)


def test_shopifys_430_is_a_refusal(tmp_path):
    with fetcher(tmp_path, Time(), *[httpx.Response(430)] * 3) as one:
        for _ in range(2):
            with pytest.raises(Exception, match="430"):
                one.get(PAGE)
        with pytest.raises(StoreBlocked):
            one.get(PAGE)


def test_an_error_that_comes_as_a_normal_answer_is_never_kept(tmp_path):
    answers = [{"errors": [{"message": "try later"}]}, {"data": {"n": 1}}]
    asked = []

    def reply(request):
        asked.append(request)
        return httpx.Response(200, json=answers[min(len(asked), 2) - 1])

    asking = Fetcher(
        user_agent="t", delay_seconds=0, respect_robots=False, cache_dir=tmp_path,
        transport=httpx.MockTransport(reply), sleep=lambda s: None,
    )  # fmt: skip
    url = "https://shop.test/api/graphql.json"
    assert "errors" in asking.post_json(url, {"query": "q"})
    assert [asking.post_json(url, {"query": "q"}) for _ in range(2)] == [{"data": {"n": 1}}] * 2
    assert len(asked) == 2  # the good answer was kept, the error was not
