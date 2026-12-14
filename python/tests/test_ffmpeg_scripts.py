"""video/ffmpeg-scripts (local runtime) and content/chat (hosted) registry entries, input handling and script checks."""
import os

import pytest

from modcluster import ModCluster, ModelNotAvailableError, Registry
from modcluster.backends import MODEL_BACKENDS, FFmpegScriptsBackend
from modcluster.backends.ffmpeg_scripts import check_script, fact_line, prepare

FFMPEG_DIR = os.environ.get("MODCLUSTER_TEST_FFMPEG_DIR", "/var/tmp/modcluster-products/ffmpeg-scripts/models")

GOOD = '''import subprocess

def run(cmd):
    print("Running:", " ".join(cmd))
    subprocess.run(cmd, check=True)

# Step 1: scale to 720p
run(["ffmpeg", "-y", "-i", "clip.mp4", "-vf", "scale=-2:720", "-c:a", "copy", "clip_720p.mp4"])

print("Done: clip_720p.mp4")
'''


def test_registry_entries():
    reg = Registry.load()
    ff, chat = reg.get("video/ffmpeg-scripts"), reg.get("content/chat")
    assert ff["status"] == "ready" and ff["local_runtime"] is True
    assert ff["hf"]["repo"] == "davolu/modcluster-ffmpeg-scripts"
    assert set(ff["files"]) == {"ffmpeg_scripts_int4g64.cr4g", "tokenizer.json", "ident_mask.u8"}
    assert set(ff["sha256"]) == set(ff["files"])
    assert chat["status"] == "ready" and chat["local_runtime"] is False
    assert chat["hf"]["repo"] == "davolu/modcluster-content-chat"
    assert ff["example_output"]["checks"]["safe"] is True
    assert chat["example_output"]["tool_call"]["name"] == "get_weather"
    assert MODEL_BACKENDS["video/ffmpeg-scripts"] is FFmpegScriptsBackend


def test_fact_lines_match_the_training_format():
    assert fact_line({"name": "talk.mp4", "kind": "video", "duration_s": 40, "width": 1280, "height": 720, "fps": 30, "has_audio": True, "size_mb": 7.6})[1] \
        == "- talk.mp4: video, 40.0 s, 1280x720, 30 fps, audio: yes, 7.6 MB"
    assert fact_line({"name": "logo.png", "width": 200, "height": 80})[1] == "- logo.png: image, 200x80"
    assert fact_line({"name": "voice.wav", "duration_s": 3.25, "size_mb": 0.5})[1] == "- voice.wav: audio, 3.2 s, 0.5 MB"
    assert fact_line("clip.mp4") == ("clip.mp4", "- clip.mp4")
    assert fact_line({"name": "/abs/dir/clip.mp4"})[0] == "clip.mp4"


def test_prepare_builds_prompt_with_follow_up():
    prompt, names, max_new = prepare({"request": "still too big, get it under 1 MB",
                                      "previous": {"request": "cut clip.mp4", "output": {"name": "clip_cut.mp4", "kind": "video", "duration_s": 20,
                                                                                         "width": 1280, "height": 720, "fps": 30, "size_mb": 7.6}}})
    assert prompt.startswith('"""\nPrevious request: cut clip.mp4\nPrevious output:\n- clip_cut.mp4: video, 20.0 s')
    assert "FFmpeg request: still too big, get it under 1 MB\n" in prompt and prompt.endswith('"""\n')
    assert names == ["clip_cut.mp4"] and max_new == 900
    assert prepare("make it 720p")[1] == []
    with pytest.raises(ValueError):
        prepare({"request": ""})


def test_check_script_accepts_safe_and_rejects_unsafe():
    cmds, out, checks = check_script(GOOD, ["clip.mp4"])
    assert checks == {"safe": True, "error": None} and out == "clip_720p.mp4" and cmds[0][0] == "ffmpeg"
    assert check_script(GOOD, [])[2]["safe"] is False  # input file was not given
    bad = GOOD.replace('"clip_720p.mp4"]', '"http://evil.example/x.mp4"]')
    assert check_script(bad, ["clip.mp4"])[2]["safe"] is False
    assert check_script("import os\nos.system('rm -rf /')\n", [])[2]["safe"] is False


def test_content_chat_has_no_local_runtime(tmp_path):
    with pytest.raises(ModelNotAvailableError) as e:
        ModCluster(cache_dir=str(tmp_path), offline=True).run("content/chat", "hi", mode="local")
    assert "huggingface.co/davolu/modcluster-content-chat" in str(e.value)


@pytest.mark.skipif(not os.path.isfile(os.path.join(FFMPEG_DIR, "ffmpeg_scripts_int4g64.cr4g")), reason="FFmpeg script weights not on this machine")
def test_real_ffmpeg_scripts_local(tmp_path):
    pytest.importorskip("tokenizers")
    mc = ModCluster(cache_dir=str(tmp_path), local_paths={"video/ffmpeg-scripts": FFMPEG_DIR}, threads=2)
    out = mc.run("video/ffmpeg-scripts", {"request": "Clean the background noise out of lecture.mp4 and keep the video as it is.",
                                          "files": [{"name": "lecture.mp4", "kind": "video", "duration_s": 40, "width": 1280, "height": 720,
                                                     "fps": 30, "has_audio": True, "size_mb": 7.6}]})
    assert out["checks"]["safe"] is True, out
    assert out["commands"] and out["commands"][0][0] == "ffmpeg"
    assert "lecture.mp4" in out["commands"][0]
    mc.close()
