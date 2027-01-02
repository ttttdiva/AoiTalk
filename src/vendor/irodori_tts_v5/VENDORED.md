# Irodori-TTS v5 inference runtime

Upstream: https://github.com/Aratako/Irodori-TTS
Revision: `2cb61fbec0594815809cb59ed01487b1c7157060` (v5 Small release).
MIT license; upstream inference modules are kept unmodified in a separate
namespace. The v5 architecture does not support earlier checkpoints. AoiTalk
keeps the existing v4 runtime for those models; training entrypoints are not
included here. The app adapter serializes access across both generations.
