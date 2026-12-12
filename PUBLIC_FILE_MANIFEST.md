# PUBLIC_FILE_MANIFEST

第一阶段源码候选。SDK 本地 Git 历史可追至 98b4e2f，参考视频测试可追至 9af0fbc。交付件的 mmh3 MIT 和第三方声明原样保留。新编参考工具只通过公开接口调用引擎。exe 计划作为 GitHub Release 独立附件。

| 实际路径 | 模块 | 来源与公开理由 |
|---|---|---|
| `CHANGELOG.md` | 发布资料 | 按候选版本新编 |
| `docs/benchmark.md` | 测试 | 按公开接口新编，说明测量条件 |
| `docs/cli.md` | CLI | v0.1.11 交付文档，公开调用参数 |
| `docs/developer.md` | 开发者文档 | 按公开接口新编，说明调用架构 |
| `docs/model-assets.md` | 模型 | 按 v0.1.11 默认参数编写，配置外部权重 |
| `docs/worker-protocol.md` | Worker | v0.1.11 交付文档，公开请求、状态、取消、恢复接口 |
| `examples/fl2va.json` | 示例 | 新编，首尾帧请求 |
| `examples/recover-latent.json` | 示例 | 新编，latent 恢复请求 |
| `examples/ref2va.json` | 示例 | 新编，参考图请求 |
| `LICENSE` | 项目许可 | Haishen Community License 定稿 |
| `LICENSES/HAISHEN-COMMUNITY-1.0.md` | 项目许可 | 用户提供定稿 |
| `LICENSES/HAISHEN-COMMUNITY-SCOPE.md` | 项目许可 | 本轮更新公开范围 |
| `NOTICE` | 第三方声明 | v0.1.11 上游 NOTICE 原文 |
| `PUBLIC_FILE_MANIFEST.md` | 审计 | 本轮生成，公开文件白名单 |
| `README.md` | 发布资料 | 已公开 README，补开发导航 |
| `sdk/python/examples/one_shot.py` | 示例 | v0.1.11 SDK，单次调用 |
| `sdk/python/examples/queue_and_wait.py` | 示例 | v0.1.11 SDK，队列调用 |
| `sdk/python/haishen/__init__.py` | SDK | v0.1.11 交付，公开 API |
| `sdk/python/haishen/client.py` | SDK | v0.1.11 交付，配置、请求、设备锁查询、过程控制和结果 |
| `sdk/python/haishen/errors.py` | SDK | v0.1.11 交付，类型化错误 |
| `sdk/python/haishen/media.py` | SDK | v0.1.11 交付，媒体读取 |
| `sdk/python/haishen/queue.py` | Worker | v0.1.11 交付，JSONL 读写 |
| `sdk/python/pyproject.toml` | SDK | v0.1.11 交付，安装依赖及许可 |
| `sdk/python/README.md` | SDK | v0.1.11 交付，API 指南 |
| `sdk/python/tests/test_offline.py` | 测试 | v0.1.11 SDK，离线接口与结果检查 |
| `sdk/python/tests/test_reference_video.py` | 测试 | v0.1.11 SDK，参考视频参数检查 |
| `THIRD_PARTY_NOTICES.md` | 第三方声明 | 上游 NOTICE 原文副本 |
| `tools/haishen_cli.py` | 参考实现 | 按 SDK API 新编，CLI、生命周期、取消、环境检查、性能与确定性 |
| `tools/install-sdk.ps1` | 安装 | 新编，安装 SDK |
| `LICENSES/THIRD_PARTY/mmh3-MIT.txt` | 第三方许可 | 固定 mmh3 基座 MIT 原文，保留上游版权 |
