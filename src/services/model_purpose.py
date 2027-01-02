"""Model purpose inference shared by catalogs and text-only routing."""
import re
from collections.abc import Mapping

_TOKEN = re.compile(r"(?:^|[-/_.:])(image|images|realtime|audio|transcribe|transcription|tts|whisper|embedding|embeddings|moderation|dall-e|sora|live|nano-banana|imagen|veo|lyria|deep-research|safety|guard|safeguard)(?=$|[-/_.:]|\d)", re.I)

def purposes_for_name(model: str) -> list[str]:
    purposes = []
    for match in _TOKEN.finditer(model):
        token = match.group(1).lower()
        purpose = ("image_generation" if token in {"image", "images", "dall-e", "nano-banana", "imagen"} else
                   "audio" if token in {"realtime", "audio", "tts", "live"} else
                   "transcription" if token in {"transcribe", "transcription", "whisper"} else
                   "embedding" if token in {"embedding", "embeddings"} else
                   "video_generation" if token in {"sora", "veo"} else
                   "music_generation" if token == "lyria" else
                   "research" if token == "deep-research" else "moderation")
        if purpose not in purposes:
            purposes.append(purpose)
    return purposes or ["chat"]

def model_purposes(provider: str, model: dict) -> list[str]:
    if provider in {"ollama", "sglang", "openai_compatible_local", "routing-profile"} or provider.endswith("-cli"):
        return ["chat"]
    architecture = model.get("architecture")
    if provider == "openrouter" and isinstance(architecture, Mapping):
        output = architecture.get("output_modalities")
        inputs = architecture.get("input_modalities")
        modality = architecture.get("modality")
        if not isinstance(output, list) and isinstance(modality, str) and "->" in modality:
            left, right = modality.split("->", 1)
            inputs, output = left.split("+"), right.split("+")
        if isinstance(output, list):
            out = {str(x).lower() for x in output}
            inp = {str(x).lower() for x in inputs} if isinstance(inputs, list) else set()
            name = str(model.get("id") or model.get("model") or "")
            if "moderation" in purposes_for_name(name):
                return ["moderation"]
            result = []
            # A model that also produces images, audio or video is a generation model, not a conversation model.
            if out == {"text"}: result.append("chat")
            if "image" in out: result.append("image_generation")
            if "audio" in out or "audio" in inp: result.append("audio")
            if "video" in out: result.append("video_generation")
            return result
    return purposes_for_name(str(model.get("id") or model.get("model") or ""))
