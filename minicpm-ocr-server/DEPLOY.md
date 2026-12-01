# MiniCPM-OCR API 部署

将 `minicpm-ocr-server-1_0/` 和 `compose.yaml` 放在同一目录。Docker 只使用服务目录作为构建上下文，首次构建会从 PyPI 安装 `minicpm-ocr==1.0.5`，并下载 Paddle GPU 环境和版面、摆正模型。部署机器需要 Linux x86-64 容器环境、支持 CUDA 12.9 的 NVIDIA GPU，以及到配置中 OCR 和 JEV 服务的网络连接。[Docker Compose GPU 配置](https://docs.docker.com/compose/how-tos/gpu-support/)

在 `compose.yaml` 同目录创建 `.env`。为调用方单独生成一把 API 服务密钥，例如运行 `python -c "import secrets; print(secrets.token_urlsafe(32))"`。

```dotenv
API_SERVER_API_KEY=填写独立生成的API服务密钥
OCR_API_KEY=填写上游OCR模型密钥
OCR_JEV_API_KEY=填写上游JEV服务密钥
```

```bash
docker compose up -d --build
curl --fail-with-body http://127.0.0.1:8966/health
```

已有镜像可在日常启动时运行 `docker compose up -d`。API 调用示例见 [接口说明](./README.md)。

| `.env` 变量 | 默认值 | 用途 |
| --- | --- | --- |
| `OCR_SERVER_URL` | `http://10.4.10.227:8222` | 上游 OCR 服务根地址 |
| `OCR_SERVED_NAME` | `minicpm-ocr` | 上游 OCR 服务的模型名 |
| `OCR_JEV_URL` | `http://10.4.10.227:8223` | 上游 JEV 服务根地址 |
| `OCR_GPU_ID` | `0` | 宿主机 GPU 编号或 UUID，供 PP-DocLayoutV3 使用 |
| `OCR_LAYOUT_WORKERS` | `1` | 版面分析模型实例数 |
| `OCR_API_BIND_HOST` | `127.0.0.1` | API 监听地址 |
| `OCR_API_PORT` | `8966` | API 宿主机端口 |

异步任务的原件、进度和结果保存在 `ocr-api-data` 数据卷中的 SQLite 数据库。保留数据卷即可在重启后继续未完成任务。

```bash
docker compose logs -f minicpm-ocr-server-1_0
```
