"""Two bounded compute lanes; automatic and publishing work never take the quick slot."""
import json


LANES = ("interactive","background")
RESUMABLE = ("workflow","transcribe","transcript-refresh","diarize","render")


def lane(kind, inputs):
    if kind in ("camera-align","camera-positions"):
        return "interactive"
    if kind not in ("voice-match","voice-reference"):
        return "background"
    value = json.loads(inputs)
    if any(value.get(key) for key in ("host_setup","automatic_reference_setup",
                                      "automatic_host_capture","automatic_followup")):
        return "background"
    return "interactive"


def task_lock(root, name):
    return root / ("worker-task.lock" if name=="background" else "worker-interactive-task.lock")
