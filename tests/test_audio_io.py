from looper.engine import AudioIO, Engine


class FakeStream:
    def __init__(self):
        self.started = self.closed = self.aborted = False
        self.latency = (0.005, 0.010)

    def start(self):
        self.started = True

    def abort(self):
        self.aborted = True

    def close(self):
        self.closed = True


def make_io(monkeypatch):
    opened = []

    def fake_open(self):
        stream = FakeStream()
        opened.append(stream)
        return stream

    monkeypatch.setattr(AudioIO, "_open", fake_open)
    engine = Engine(samplerate=8000, max_loop_seconds=1)
    return AudioIO(engine, 0, 0, 1, 2), engine, opened


def test_running_stream_is_not_restarted(monkeypatch):
    io, engine, opened = make_io(monkeypatch)
    for _ in range(3):
        engine.blocks_processed += 10
        assert not io.check_stalled()
    assert len(opened) == 1


def test_stalled_stream_is_reopened(monkeypatch):
    io, engine, opened = make_io(monkeypatch)
    engine.blocks_processed = 5
    assert not io.check_stalled()
    assert io.check_stalled()          # no new blocks since last check
    assert opened[0].aborted and opened[0].closed
    assert len(opened) == 2 and opened[1].started
    assert io.restarts == 1
    assert not io.check_stalled()      # first check after a restart only takes a baseline


def test_repeated_stalls_fall_back_to_high_latency(monkeypatch):
    io, engine, opened = make_io(monkeypatch)
    assert io._params["latency"] == "low"
    stalls = 0
    while stalls < 3:
        if io.check_stalled():
            stalls += 1
    assert io._params["latency"] == "high"


def test_engine_latency_set_from_stream_and_offset(monkeypatch):
    io, engine, opened = make_io(monkeypatch)
    assert engine.latency_samples == 120          # (5 + 10) ms at 8 kHz
    io.set_latency_offset(-5.0)
    assert engine.latency_samples == 80
