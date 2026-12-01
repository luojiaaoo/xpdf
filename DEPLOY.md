# xpdf 部署

## 环境要求

在仓库根目录使用 `compose.yaml` 启动 API server、OCR 和 JEV。部署机器需要 Linux x86-64 容器环境和支持 CUDA 12.9 的 NVIDIA GPU。首次构建 API server 会安装 `minicpm-ocr==1.0.5`，并下载 Paddle GPU 环境和版面、摆正模型。[Docker Compose GPU 配置](https://docs.docker.com/compose/how-tos/gpu-support/)

## 下载模型

安装 Git LFS 后，在仓库根目录运行下载脚本。

```bash
bash script/download_model.sh
```

脚本将三个模型下载到 `./models/` 下的 `MiniCPM-OCR-1.0`、`MiniCPM-OCR-1.0-DSpark` 和 `MiniCPM-OCR-Jev`，Compose 直接挂载这些目录。下载中断时可再次运行同一命令。

## 配置并启动

在仓库根目录复制 `.env.example`，然后在 `.env` 中填写 `API_SERVER_API_KEY`。可运行 `python -c "import secrets; print(secrets.token_urlsafe(32))"` 生成密钥。

```bash
cp .env.example .env
```

```bash
docker compose up -d --build --wait
curl --fail-with-body http://127.0.0.1:8966/health
```

宿主机在所有网卡上发布 API server 端口，其他机器可以通过 `http://<宿主机地址>:8966` 调用。OCR 和 JEV 接入 Compose 内部网络，分别通过 `http://service_minicpm-ocr-1_0:18499` 和 `http://minicpm-ocr-jev:8030` 接受 server 请求。

已有镜像可在日常启动时运行 `docker compose up -d`。API 调用示例见 [接口说明](./README.md#调用方式)。

## 配置参数

| `.env` 变量 | 默认值 | 用途 |
| --- | --- | --- |
| `OCR_GPU_ID` | `0` | OCR、JEV 和 API server 共用的宿主机 GPU 编号或 UUID |
| `OCR_MODEL_GPU_MEM_UTIL` | `0.5` | OCR vLLM 显存比例 |
| `OCR_JEV_GPU_MEM_UTIL` | `0.35` | JEV vLLM 显存比例 |
| `OCR_STARTUP_TIMEOUT_SEC` | `15` | 文档解析 SDK 等待 OCR 服务就绪的超时秒数 |
| `OCR_LAYOUT_WORKERS` | `1` | 版面分析模型实例数 |
| `OCR_API_PORT` | `8966` | API 宿主机端口 |

## 日志与任务数据

异步任务的原件、进度和结果保存在 `ocr-api-data` 数据卷中的 SQLite 数据库。保留数据卷即可在重启后继续未完成任务。

```bash
docker compose logs -f minicpm-ocr-server-1_0
```
