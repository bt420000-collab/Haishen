# 开发者接入

运行 `powershell -File tools/install-sdk.ps1` 安装 Python SDK。下面的命令从公开仓库根目录执行。输入素材路径相对当前目录，模型另行配置。

```powershell
python tools/haishen_cli.py --exe ./haishen.exe --models ./models check
python tools/haishen_cli.py --exe ./haishen.exe --models ./models run examples/fl2va.json
python tools/haishen_cli.py --exe ./haishen.exe --models ./models run examples/ref2va.json
```

参考 CLI 负责读取请求、检查工具环境、启动与关闭 Worker。SDK 通过 JSONL 提交任务，通过事件和结果文件获取状态。设备锁的所有权由引擎负责，调用端通过 SDK 查询占用进程，并在启动时处理设备冲突。协议详见 [Worker 协议](worker-protocol.md)。

给 `run` 加上 `--cancel-after 1` 可在提交后请求取消。任务仍需到达引擎的取消检查点。若 VAE 阶段失败并留下了 latent 及其元数据，按原请求保留模式、权重和参数，填入新的输出路径，通过 `run examples/recover-latent.json` 提交恢复。示例参数需替换为实际失败任务的值。
