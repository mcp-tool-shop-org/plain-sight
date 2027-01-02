import json
import sys
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
import torch
from fastmcp.exceptions import ToolError
from PIL import Image

from plain_sight import cli, server
from plain_sight.engine import PINNED_MODEL_REVISION, Florence2Engine


class Inputs(dict):
    def to(self, device):
        assert device == "cpu"
        return self


class Adapter:
    def __init__(self):
        self.loads = []
        self.batches = []
        self.failure = None

    def from_pretrained(self, name, **options):
        self.loads.append(options)
        if self.failure:
            raise self.failure
        return self

    def eval(self):
        return self

    def to(self, device):
        assert device == "cpu"
        return self

    def parameters(self):
        return iter(())

    def __call__(self, *, text, images, padding, return_tensors):
        assert padding and return_tensors == "pt"
        self.batches.append(len(images))
        return Inputs(tasks=text, pixel_values=torch.ones(len(images)))

    def generate(self, *, tasks, **options):
        assert torch.is_inference_mode_enabled()
        return tasks

    def batch_decode(self, rows, **options):
        return rows

    def post_process_generation(self, row, *, task, image_size):
        assert task == row
        text = "knight" if task == "<CAPTION>" else "A knight standing next to a cheetah"
        return {task: f"{text} {image_size[0]}"}


@pytest.fixture
def adapter(monkeypatch):
    backend = Adapter()
    monkeypatch.setitem(sys.modules, "transformers", SimpleNamespace(
        AutoProcessor=backend, AutoModelForImageTextToText=backend, __version__="local",
    ))
    monkeypatch.setattr(server, "engine", Florence2Engine(device="cpu", dtype="float16", revision=" "))
    monkeypatch.setenv("PLAIN_SIGHT_DEVICE", "cpu")
    monkeypatch.setenv("PLAIN_SIGHT_BATCH_SIZE", "2")
    return backend


def images(path):
    result = []
    for i in range(3):
        img = path / f"{i}.png"
        Image.new("RGB", (i + 4, 3)).save(img)
        result.append(str(img))
    return result


def test_parallel_load_and_selftest(tmp_path, adapter):
    path = images(tmp_path)[0]
    with ThreadPoolExecutor(2) as pool:
        assert len(list(pool.map(server.describe_image, [path, path]))) == 2
    assert len(adapter.loads) == 2  # one processor and one model
    assert all(call["revision"] == PINNED_MODEL_REVISION for call in adapter.loads)
    assert adapter.loads[1]["torch_dtype"] is torch.float16
    assert server.read_text(path)["text"]
    assert server.engine.selftest()["passed"]


def test_cli_and_tools_keep_order_and_isolate_invalid_images(tmp_path, adapter):
    paths = images(tmp_path)
    report = tmp_path / "report.json"
    result = server.describe_batch(paths, manifest_path=str(report))
    assert result["described"] == 3 and adapter.batches == [2, 1]
    assert json.loads(report.read_text())["written"] == 3
    assert server.describe_batch(paths)["skipped_existing"] == 3
    assert adapter.batches == [2, 1]
    assert cli.main(["batch", *paths, "--overwrite"]) == 0
    assert adapter.batches == [2, 1, 2, 1]
    for i in range(3):
        assert (tmp_path / f"{i}.txt").read_text().endswith(str(i + 4))
    (tmp_path / "0.png").write_bytes(b"invalid")
    assert server.describe_batch(paths, write_sidecars=False)["errors"] == 1


def test_dataset_boundary_before_load(tmp_path, adapter, monkeypatch):
    files = tmp_path / "images"
    files.mkdir()
    paths = images(files)
    other = images(tmp_path)[0]
    monkeypatch.setenv("PLAIN_SIGHT_ROOT", str(files))
    for tool in [server.read_text, server.describe_image]:
        with pytest.raises(ToolError):
            tool(other)
    with pytest.raises(ToolError):
        server.describe_batch([other])
    with pytest.raises(ToolError):
        server.describe_batch(paths, out_dir=str(tmp_path / "other"))
    with pytest.raises(ToolError):
        server.describe_batch(paths, manifest_path=str(files / "report.csv"))
    with pytest.raises(ToolError):
        server.describe_batch(paths, manifest_path=str(tmp_path / "report.json"))
    with pytest.raises(ToolError):
        server.read_text(str(files / "log.txt"))
    assert not adapter.loads


def test_manifest_error_and_memory_failure(tmp_path, adapter):
    paths = images(tmp_path)
    adapter.failure = RuntimeError("out of memory")
    with pytest.raises(ToolError, match="out of memory"):
        server.describe_batch(paths)
    assert not server.engine.loaded
    assert cli.main(["batch", *paths]) == 2
    assert len(adapter.loads) == 2
    adapter.failure = None
    with pytest.raises(ToolError, match="Cannot write batch manifest"):
        server.describe_batch(paths, manifest_path=paths[0] + "/report.json")



def test_batch_configuration_and_root_links(tmp_path, adapter, monkeypatch):
    paths = images(tmp_path)
    monkeypatch.setenv("PLAIN_SIGHT_BATCH_SIZE", "0")
    with pytest.raises(ToolError, match="BATCH_SIZE"):
        server.describe_batch(paths)
    monkeypatch.setenv("PLAIN_SIGHT_BATCH_SIZE", "1")
    adapter.failure = RuntimeError("broken load")
    assert cli.main(["batch", *paths]) == 2
    adapter.failure = None
    (tmp_path / "taken.json").write_text("{}")
    with pytest.raises(ToolError, match="new manifest"):
        server.describe_batch(paths, manifest_path="taken.json")
    (tmp_path / "alias.png").symlink_to(paths[0])
    with pytest.raises(ToolError, match="direct path"):
        server.describe_image("alias.png")
