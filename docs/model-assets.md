# Haishen v0.1.11 模型依赖

将合法取得的兼容资产放在 `--models DIR` 下。发行包不含模型权重。以下名称对应引擎的默认查找路径。

| 用途 | 相对模型目录的路径 |
|---|---|
| 默认文本与视觉编码器 | `text_encoders/qwen3vl_32b_h3_ultra_uncensored_heretic_int8_convrot.safetensors` |
| 视频 VAE | `vae/minimax_h3_video_vae_int8_convrot.safetensors` |
| 音频 VAE | `vae/minimax_h3_audio_vae_fp32.safetensors` |
| T2VA / FL2VA 基座 | `diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors` |
| T2VA / FL2VA Pika | `loras/pika_h3_flex_fl2va_v1_bf16.safetensors` |
| Ref2VA（含参考视频）基座 | `diffusion_models/minimax_h3_ref2va_pruned_int8_convrot.safetensors` |
| Ref2VA Pika | `loras/pika_h3_flex_ref2va_v1_bf16.safetensors` |

两种基座按调用模式选择。默认编码器是 Heretic INT8 ConvRot，`--text-encoder PATH` 可以显式选择兼容的编码器。

NVFP4 是可选生产路径。它需要对应模式的打包 DiT（`--nvfp4`）和配套基座（`--dit`）。已合并 Pika 的打包资产无需再加载 Pika。TARA 动作迁移还需要对应 Pika 或 DMD 档的专用模型资产，普通 T2VA、FL2VA 和 Ref2VA 不需要这些资产。
