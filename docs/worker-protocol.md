# Haishen Worker 协议

队列是文件，结果是文件，状态是日志里的一行。Worker 不新增 HTTP、数据库或调度框架：
它只做「读队列 → 渲染 → 写结果」这一件事，并把所有权和恢复做扎实。

## 队列文件（JSONL）

每行一个任务，**只消费带换行的完整行**：没有换行的行留到下一次读取，所以追加写入是安全的。
空行与 `#` 开头的行被忽略。未知字段直接拒绝该行（不猜、不静默丢弃）。

| 字段 | 必填 | 含义 |
|---|---|---|
| `id` | 是 | 任务 id；同一 Worker 进程内必须唯一，重复 id 被拒绝 |
| `prompt` / `prompt_file` | 二选一 | 提示词文本或文件 |
| `seed` | 否 | 采样种子，缺省取 Worker 的 `--seed` |
| `width` / `height` / `frames` | 否 | 规格，缺省取 Worker 的引擎选项 |
| `out` | 是 | 输出 MP4 路径；已存在则该任务记为 `skipped` |
| `attention` / `sparse` / `tau` / `sparse_start_fraction` / `sparse_min_tokens` | 否 | 采样配置；只给稀疏调参而不给 `sparse` 会报错（不静默忽略） |
| `nvfp4` / `dit` / `text_encoder` / `no_lora` / `lora` | 否 | 资产覆盖；`lora` 与 `nvfp4`、`no_lora` 同给会被拒绝 |
| `first_frame` / `last_frame` | 否 | FL2VA 条件图（v0.1.5 起）；两者可只给一个 |
| `reference` | 否 | Ref2VA 参考图（v0.1.5 起）；字符串或字符串数组，最多 9 张。与 `first_frame` / `last_frame` 互斥；带 `nvfp4` 时必须同时给 `dit`（打包权重的配套基座） |
| `reference_video` | 否 | v0.1.7 新增；单个视频路径，在参考图片之后参与 Ref2VA。需要 `ref2va_video` 能力；24 fps 取片首、参考长度向下对齐 `17k+5`，输出仍生成同期声；与首尾帧互斥 |
| `native_temporal` / `tara_preset` / `reference_image_size` | 否 | v0.1.8 单段 TARA。`native_temporal: true`，`tara_preset` 为 `pika` 或 `dmd`，`reference_image_size` 为 `match` 或 `max`。需 1–4 张参考图、动作视频、配方权重和稠密 BF16。调用方查询 `tara_pika` 或 `tara_dmd` 并封装源音轨。旧任务省略这些字段 |
| `latent` | 否 | 用一个已有的 latent 恢复解码，不再跑 DiT |
| `regenerate_of` | 否 | 本任务是哪个任务的重做 |
| `vae_chunked` | 否 | 分块流式 VAE 解码（默认开；关掉用于和整段解码对比） |
| `fail_vae` | 否 | 故障注入：latent 落盘后让 VAE 阶段失败 |

## 控制目录

| 文件 | 内容 | 作用 |
|---|---|---|
| `cancel` | 每行一个任务 id，或 `*` | 在安全点取消任务 |
| `regenerate` | 每行一个任务 id，或 `*` | 结束后把该任务重做一次，输出到 `<stem>-r1.mp4`、id 为 `<id>-r1`；只有第一轮读这个文件，所以 `*` 不会让 Worker 循环 |
| `stop` | 任意文本 | 当前镜头结束后退出 |

控制文件按「读全量 → 改 → 原子替换」写入，调用方追加 id 不会破坏已有内容。

## 一个任务的产物

| 文件 | 何时写 | 内容 |
|---|---|---|
| `<out>.mp4` | 成功 | 视频 H.264 + 音频 AAC；先写临时文件、回读校验、再改名，失败时临时文件随 drop 删除 |
| `<stem>.result.json` | 每个终态 | 该任务的记录（见下表），原子写入 |
| `<stem>.jsonl` | 任务开始 | 逐阶段 trace；同名已存在时写 `<stem>.<round>.jsonl`，不覆盖旧记录 |
| `<stem>.latent.safetensors` | DiT 完成后、VAE 之前 | 最终 latent；成功或取消后删除，失败时保留 |
| `<stem>.latent.json` | 与 latent 同时 | 这份 latent 是用什么做的（模型、规格、seed、注意力、稀疏），恢复时核对 |

`<stem>` 是 `out` 去掉扩展名：`out=shot1.mp4` 时，记录是 `shot1.result.json`、trace 是 `shot1.jsonl`，
不是 `shot1.mp4.result.json`。调用方按 `out.with_extension(...)` 取路径，也可以直接读记录里的 `trace` 字段。

## result.json

| 字段 | 含义 |
|---|---|
| `job` / `status` / `error` / `reason` | 任务 id、终态、失败原因 |
| `round` | 第几轮（重做时为 1） |
| `elapsed_s` | 该任务墙钟秒数 |
| `seed` / `frames` / `width` / `height` | 实际规格 |
| `out` / `latent` / `trace` | 产物路径；`latent` 只在还留着时给出 |
| `logical_read_bytes` / `logical_read_time_ns` | **本任务**从权重文件逻辑读取的字节数与读调用耗时（进程累计计数器的差值） |
| `h2d_enqueued_bytes` | **本任务**交给上传流的字节数 |
| `warm_before` / `engine_after` | 任务前后引擎持有什么 |
| `cuda_allocated_bytes` / `cuda_allocated_high_water_bytes` | 任务结束时的 CUDA 分配与峰值 |
| `host` / `cache` | 进程工作集与私有字节、权重缓存占用 |

`status` 取值：`done`、`failed`、`cancelled`、`rejected`（未运行即拒绝）、`skipped`（输出已存在）。
被判为「重复 id」的任务不写 result.json（它的 `out` 可能属于另一条任务），只在日志里留一行。

## trace 事件

`start`、`tokenizer`、`conditions`、`text_encode`、`condition_encode`、`room_for_text`、`room_for_dit`、
`pipeline_budget`、`dit_calibration`、`initial_noise`、`dit_step`、`latent_saved`、`gemm_algorithms`、
`room_for_vae`、`vae_plan`、`video_vae_load`、`video_vae_decode`、`audio_vae_load`、`audio_vae_decode`、
`media_encode`、`media_readback`、`complete`、`failure`、`latent_resume`、`vae_failure_injected`、
`stale_partial_removed`、`checkpoint`。

v0.1.5 起，带条件输入的任务多两条事件：`conditions` 记录这次用了哪几张图（`first_frame` / `last_frame` /
`reference` 原始路径、`keyframes` 的 `frame_index` 与适配后尺寸、`references` 的适配后尺寸），
`condition_encode` 记录每条条件 latent 的形状与内容指纹。

视频参考的 `conditions.video` 另记实际参考帧数、尺寸、源帧索引和 Qwen 成对时间标签。
`room_for_conditions` 记录复用 Worker 在视觉条件前释放的上一镜 DiT/解码器；Worker 进程仍复用。
不带视频时，latent sidecar 的条件结构兼容 v0.1.6；带视频时恢复校验包含视频路径。

每条事件带 `elapsed_from_start_ms` 与当时的 `cuda_allocated_bytes`、`wddm_local_*`。
trace 里的 `logical_checkpoint_read_bytes`、`logical_checkpoint_read_time_ns`、
`async_weight_upload_enqueued_bytes` 是**进程累计**值；per-task 口径看 result.json。
`logical_*_time_ns` 是读调用内部耗时，**不是**磁盘忙碌时间。

`text_encode` 带 `context_fnv`、`latent_saved` 带 `video_fnv`/`audio_fnv`、`latent_resume` 带同样的
两个值：它们是张量内容的 64 位指纹，用来判断两次运行是不是同一个结果，而不必保留张量。

v0.1.3 起，`initial_noise` 带初始噪声的两个指纹，`dit_step` 带**每一步** latent 的
`video_fnv`/`audio_fnv`，`dit_calibration` 带 NVFP4 激活量化校准状态在复位前后的指纹
（`state_fnv_before` / `state_fnv`）。有了这三个事件，两次运行第一处出现差异的张量可以直接读出来，
不必从成片的像素差反推。

v0.1.4 起（引擎提交 `57231c0`），trace 还能回答「这次到底跑了什么」：

| 事件 / 字段 | 含义 |
|---|---|
| `start.consistent_gemm` | 本任务是否固定 GEMM 算法选择。**v0.1.4 起默认就是 `true`**（不带标志即一致模式），`--timed-gemm` 时为 `false` |
| `dit_step.unit_names` | DiT 的全部单元名（token_refiner 的 block 在前，然后是主 block），下标即单元序号 |
| `dit_step.resident_unit_indices` / `streamed_unit_indices` | 这一步设备常驻的单元、逐块读取的单元（都是 `unit_names` 的下标） |
| `dit_step.read_order` | 这一步**请求读取**单元的顺序（流送单元的读取/上传顺序） |
| `dit_step.enter_order` | 这一步**进入**单元的顺序（常驻与流送都在内，即 block 的执行顺序） |
| `gemm_algorithms`（`stage` = `dit` / `job`） | 本进程为每个 GEMM 形状实际运行的算法，见下 |

`gemm_algorithms` 的字段：

| 字段 | 含义 |
|---|---|
| `consistent` | 是否一致模式 |
| `matmul` | 计时选优为普通 GEMM 形状选中的算法，每行 `kind bias m n k` + 8 个 64 位字（cuBLASLt 交给后端的算法本体）；`kind` 0=BF16、1=FP32、2=FP16 |
| `nvfp4` | 同上，NVFP4 GEMM，每行 `m n k` + 8 个字 |
| `int8` | INT8 GEMM 的分块，每行 `m n k rank config group_m`；**每种分块逐位相同**，所以它只说明跑了哪种分块 |
| `consistent_matmul` | 一致模式为 `kind bias n k` 选出的算法（`m` 报的是提问时的行数 4096，不是某次调用的形状） |
| `consistent_nvfp4` | 同上，NVFP4 |
| `consistent_fallbacks` | 一致模式选中的算法跑不了某次调用的形状、退回启发式首答的次数 |

两份 trace 的 `matmul` / `nvfp4` 行只要有一个字不同，就是同一形状跑了不同算法；两次运行的输出
是否因此不同，取决于那两个算法在这一个形状上是否舍入相同。比对工具：
`runs/worker/concurrency/plan-diff.py <trace.jsonl> …`。

## 取消

取消在安全点响应：任务开始前、每个采样步之间、VAE 之前、每个 VAE 分块之间。
被取消的任务：

- 不写媒体，删除自己的 latent（调用方要的是停下来，不是留一份待解码的 latent）；
- result.json 记 `cancelled`；
- Worker 继续接下一个任务——取消不会让 Worker 失效。

## 失败与恢复

DiT 完成即把 latent 落盘，**再**进 VAE。VAE 失败（显存不足、注入故障等）时 latent 与它的元数据
留在磁盘上，调用方用一个带 `latent` 字段的新任务恢复解码：

```json
{"id":"shot-01-recover","prompt_file":"...","seed":1,"width":672,"height":384,"frames":73,
 "out":".../shot-01-recover.mp4","latent":".../shot-01.latent.safetensors"}
```

恢复时核对 `latent.json` 里的模型、规格、seed、注意力与稀疏配置，任何一项与本任务不一致就拒绝
（例如「the latent was made with seed=1 and this run asks for 2」），不会把别人的资产解码成一条镜头。
恢复任务不重跑 DiT，trace 里没有 `dit_step`。

## 异常退出与重启

- 设备锁 `haishen-device-<n>.lock` 记录持有者 pid、该进程的开始时间与这张卡的 PCI bus id；进程消失后
  锁视为陈旧，重启的 Worker 直接接管，并在 `worker_start` 里记 `stale_lock_pid`（被接管的 pid）。
  v0.1.3 起锁文件用原子创建写入，pid 相同但开始时间不同（pid 被复用）判为陈旧，临时目录里若已有
  另一把活锁指向同一张物理卡（ordinal 映射变化或多进程同卡）则拒绝启动；Worker 退出时只删除仍属于
  自己的锁文件。
- 已完成的任务不会重跑：输出已存在即 `skipped`。
- 被中断的任务留下的半成品叫 `<输出名>.partial-<随机>.mp4`，属于**这一个输出**；
  同一个输出再次被尝试时先把它们清掉（`stale_partial_removed` 事件），不会碰别的输出的文件。
- 重启后引擎从冷启动开始，因此**第一个镜头是冷启动耗时**，后面的镜头是热耗时。

## 资源所有权

一张卡一个 Worker、一个队列目录。设备锁保证不会有两个 Worker 无协调地抢同一张卡；
跨卡调度由上层调度器决定，Haishen 不写死。
