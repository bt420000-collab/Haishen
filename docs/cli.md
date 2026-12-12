# Haishen CLI

```
haishen t1 --models DIR --prompt-file PATH --out FILE.mp4 [engine options]
haishen worker --models DIR --jobs FILE.jsonl [engine options] [--control DIR] [--log FILE]
                [--stop-on-error] [--max-failures N] [--watch]
haishen capabilities [--device N] [--budget-gib N] [--policy eco|balanced|turbo] [--cache-gib N]
haishen --version
haishen --help
```

## 引擎选项（t1 与 worker 共用）

| 选项 | 默认 | 含义 |
|---|---|---|
| `--models DIR` | 必填 | 模型目录；引擎只从这里取资产，源码内无本机路径 |
| `--text-encoder PATH` | `<models>/text_encoders/qwen3vl_32b_h3_ultra_uncensored_heretic_int8_convrot.safetensors` | 文本编码器 |
| `--width` / `--height` | 672 / 384 | 画布，32..1344，且宽×高 ≤ 1344×768 |
| `--frames` | 73 | 帧数，5..192；实际帧数按 `17k+5` 向上对齐 |
| `--seed` | 1 | 采样种子 |
| `--device` | 0 | CUDA 设备序号 |
| `--budget-gib` | 14 | 计划使用的 CUDA 显存上限 |
| `--attention bf16\|int8fp8` | bf16 | 注意力精度 |
| `--sparse sol\|vsa\|veda` | 关 | 块稀疏注意力；`--tau`、`--sparsity`、`--reference-sparsity`、`--sparse-start-fraction`、`--sparse-min-tokens` 为其参数 |
| `--nvfp4 PATH` | 关 | 预量化 NVFP4 DiT，替换 block 线性层 |
| `--nvfp4-stream-keep N` | 关 | 流送时最多常驻的 block 数（需配合 `--nvfp4`） |
| `--dit PATH` | 关 | 替代 models 目录里的 DiT（例如合并了 LoRA 的副本） |
| `--lora PATH` | 关 | 替代 models 目录里的 Pika LoRA（`--nvfp4` 与 `--no-lora` 同时给出时拒绝） |
| `--first-frame PATH` | 关 | FL2VA 首帧条件图：拉伸到画布，latent 落在第 0 帧 |
| `--last-frame PATH` | 关 | FL2VA 尾帧条件图：等比覆盖画布并居中裁切，latent 落在最后一帧 |
| `--reference PATH` | 关 | Ref2VA 参考图，可重复给出（最多 9 张）：等比缩到画布面积（只缩不放、32 的倍数）。与 `--first-frame` / `--last-frame` 互斥；带 `--nvfp4` 时必须同时给 `--dit`（打包权重的配套基座） |
| `--reference-video PATH` | 关 | v0.1.7 新增：一段视觉参考视频，排在参考图之后，按 `<Video 1>` 引用。片首 24 fps 按时间戳保持前帧取样，最多取输出帧数，再向下对齐到 `17k+5`；不足 5 帧拒绝。声音由模型生成，不沿用参考音轨 |
| `--native-temporal` | 关 | v0.1.8 的 TARA 单段模式。需要 1–4 张参考图、一段动作视频、显式 TARA 权重和稠密 BF16 注意力。动作视频与目标使用相同的帧网格 |
| `--tara-preset pika\|dmd` | pika | TARA 的六步 LCM/Pika 或八步 Euler/Simple，分别使用对应配方的权重。DMD 需同时提供 `--dit` 和 `--nvfp4` |
| `--reference-image-size match\|max` | match | TARA 图片准备先限制在约 1 MP。`match` 再按画布面积缩小，`max` 保留前一步的参考尺寸。 |
| `--no-lora` | 关 | 不加载 Pika LoRA |
| `--policy eco\|balanced\|turbo` | eco | 进程内权重缓存预算：0 / 8 GiB / 32 GiB |
| `--cache-gib N` | 随 policy | 覆盖缓存预算，0..256 |
| `--timed-gemm` | 关 | GEMM 回到**计时选优**：每个形状的每个候选只计时一次，取最快者。选中的算法随测量噪声变，同一输入的两次运行可能给出**内容不同**的镜头 |
| `--consistent` | **开（v0.1.4 默认）** | v0.1.3 的拼写，含义不变：GEMM 走启发式命名的算法，不做计时选优。v0.1.4 起不带标志就是这个行为，显式给出仍然接受 |
| `--reuse-projections` | 关 | 末层让 `projected` 复用 `qkv` 的显存 |
| `--fail-vae` | 关 | 故障注入：latent 落盘后让 VAE 阶段失败（恢复测试用） |
| `--fixture PATH` / `--fixture-out PATH` / `--block-only` / `--teacher-force` | 关 | 单步算术误差定位用 |
| `--repeat N` | 1 | 一次进程内渲染 N 次 |

## t1

渲染一个镜头并写出 MP4（视频 H.264 + 音频 AAC，24 fps，音频 32 kHz 立体声）。
输出是原子提交：先写临时文件，回读校验通过后再改名为目标路径，失败时临时文件随 drop 删除。

### 三种能力（v0.1.5 起）

| 能力 | 输入 | 条件如何进入推理 |
|---|---|---|
| T2VA | 只给 prompt | 无条件行；文本编码走 `encode` |
| FL2VA | `--first-frame` 和/或 `--last-frame` | 图片进 Qwen3-VL 视觉通道拼进提示词；同一张图过视频 VAE 编码器出 latent，落在第 0 帧 / 最后一帧，混 `0.999·clean + 0.001·noise` |
| Ref2VA | 一张或多张 `--reference` | 图片进视觉通道（提示词里用 `<Picture N>` 指代）；同一张图过视频 VAE 出 ref latent，随每一步采样回灌 |
| Ref2VA 视频参考 | 有序 `--reference` 加 `--reference-video` | 图片在前、视频在后；视频 VAE 编码完整参考前缀，Qwen 以 2 fps 取样、成对编码并使用平均时间标签；奇数末帧重复补齐。输出帧数仍由生成请求决定 |
| TARA 动作迁移 | `--native-temporal`，1–4 张图加动作视频，显式 TARA 权重 | 动作视频时间坐标与目标对齐，限制目标到动作视频的注意力。引擎输出包含生成音轨的 MP4 |

条件图由 ffmpeg 解码（PNG/JPEG），因此引擎不新增图像解码依赖。
keyframes 与 references 互斥：一次运行要么锚定首尾帧，要么带参考图片/视频。
视频参考需要 `capabilities` 明确声明 `ref2va_video`；旧版 `ref2va` 仅表示参考图片能力。
视频上的显示旋转标签处理与本机 Legacy 的 PyAV 路径一致；不会只在原生路径自动旋转。
trace 里的 `conditions` 记录实际用了哪些图、落在哪一帧、适配后的尺寸；
`text_encode` 的 `shape` 包含视觉块，`condition_encode` 记录每条条件 latent 的形状与内容指纹。

## worker

常驻一张卡，按行消费 JSONL 队列。详见 [worker-protocol.md](worker-protocol.md)。

- 启动时读取整个队列文件；`--watch` 时继续重读新追加的**完整行**（没有换行的行留到下次）。
- 失败不退出（除非 `--stop-on-error`）；累计失败数达到 `--max-failures` 时，非 watch 模式退出、watch 模式记录告警并继续。
- 一张卡一个 Worker：启动时在临时目录写 `haishen-device-<n>.lock`（内容是 pid），
  锁里的进程还活着就拒绝启动；进程已消失的锁视为陈旧，可以接管——这正是崩溃后能重启的原因。
  Worker 退出时删除自己的锁。

## capabilities

输出一行 JSON，供调用方在**提交任务之前**决定用哪个后端：

```json
{
  "engine": "haishen", "version": "0.1.5",
  "capabilities": ["t2va", "fl2va", "ref2va"],
  "output": {"container": "mp4", "video_codec": "h264", "audio_codec": "aac",
             "fps": 24, "audio_sample_rate": 32000, "audio_channels": 2},
  "limits": {"min_width": 32, "max_width": 1344, "min_height": 32, "max_height": 1344,
             "max_pixels": 1032192, "min_frames": 5, "max_frames": 192},
  "sampling": {"steps": 6},
  "device": {"index": 0, "name": "NVIDIA GeForce RTX 5060 Ti", "compute_capability": "12.0",
             "multiprocessor_count": 36, "integrated": false,
             "total_bytes": 17074749440, "free_bytes": 15908995072,
             "wddm_budget_bytes": 16024338432, "wddm_used_bytes": 115343360,
             "pci_bus_id": "0000:01:00.0"},
  "planned_cuda_limit_bytes": 15020384256, "cache_budget_bytes": 8589934592, "policy": "balanced"
}
```

`wddm_*` 与 `free_bytes` 是**本进程视角**：它不包含同一张卡上其他进程已占用的显存。
与别的进程共用一张卡时，调用方必须自己预留余量。

## 退出码

`0` 成功；非 `0` 表示进程以错误结束（worker 在达到失败上限、或队列文件无法读取时返回非 0）。
每条错误都写到 stderr，任务的失败原因同时写进 `<out>.result.json` 的 `error` 字段。

模型目录、默认权重及可选量化格式见[模型依赖](model-assets.md)。
