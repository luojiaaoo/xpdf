# xpdf

xpdf 使用 Docker Compose 部署 MiniCPM-OCR 和 JEV，提供图片与 PDF 文档解析、字段抽取和 OCR 结果评分 API。

## 快速启动

部署主机需要 Docker Compose、Git LFS 和支持 CUDA 12.9 的 NVIDIA GPU。在仓库根目录下载模型并复制配置。

```bash
bash script/download_model.sh
cp .env.example .env
```

在 `.env` 中填写 `API_SERVER_API_KEY`，然后启动服务并检查 API 是否可用。

```bash
docker compose up -d --build --wait
curl --fail-with-body http://127.0.0.1:8966/health
```

GPU 分配、端口和数据卷配置见 [部署说明](./DEPLOY.md)。

## 调用方式

默认端口为 `8966`。在部署主机上使用 `http://127.0.0.1:8966`，从其他机器调用时使用部署主机的地址。将部署时生成的 `API_SERVER_API_KEY` 设置为调用端的 `MODELBEST_API_KEY`，通过 Bearer 请求头发送。

```bash
BASE_URL=http://127.0.0.1:8966
AUTH="Authorization: Bearer ${MODELBEST_API_KEY:?请先设置调用密钥}"
```

## 接口一览

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| `POST` | `/v1/document-parse` | 同步解析图片，返回 `200` |
| `POST` | `/v1/document-parse/jobs` | 提交图片或 PDF 解析任务，返回 `202` |
| `GET` / `DELETE` | `/v1/document-parse/jobs/{id}` | 查询或取消解析任务 |
| `POST` | `/v1/kie` | 同步抽取图片字段，返回 `200` |
| `POST` | `/v1/kie/jobs` | 提交图片或 PDF 抽取任务，返回 `202` |
| `GET` / `DELETE` | `/v1/kie/jobs/{id}` | 查询或取消抽取任务 |
| `POST` | `/v1/chat/completions` | [JEV 评分和候选选优](#jev-评分) |
| `GET` | `/v1/models` | 查询可用模型 |

## 文档解析和字段抽取

使用 `multipart/form-data` 的 `file` 字段上传原件。同步接口接收 PNG、JPEG、GIF、BMP 或 WebP，单图最多 24 MiB。异步接口也接收 PDF，原件最多 64 MiB。PDF 最多 500 页，以 144 DPI 渲染。每页最多 4000 万像素，单边最多 8192 像素。GIF 取第一帧。

| 表单字段 | 文档解析 | 字段抽取 |
| --- | --- | --- |
| `file` | 必填 | 必填 |
| `model` | 默认 `MiniCPM-OCR-1.0` | 默认 `MiniCPM-OCR-1.0` |
| `upright` | `true` 或 `false`，默认 `true` | `true` 或 `false`，默认 `false` |
| `recognize_seal` | 默认 `true`。设为 `false` 时，印章块保留位置，内容为空，状态为 `skipped_seal` | 仅用于文档解析 |
| `fields` | 仅用于字段抽取 | 必填。用 JSON 数组字符串传 1 至 20 个字段名。去除首尾空白后应非空且互不重复，字段名中不能有单双引号或换行 |

```bash
curl --fail-with-body "$BASE_URL/v1/document-parse" -H "$AUTH" -F 'file=@page.png'

curl --fail-with-body "$BASE_URL/v1/kie/jobs" -H "$AUTH" \
  -F 'file=@report.pdf' -F 'fields=["Invoice number","Total amount"]'
```

同步接口返回单页结果，异步任务把同样的结果放在 `pages[]`。`metadata.page_index` 从 0 开始。文档解析的 `choices[0].message.content` 为 Markdown，表格用 HTML，公式用 LaTeX。字段抽取的同一字段为模型输出的字符串，解析 JSON 失败时可保留原文。`###` 表示未找到该字段。

`ocr` 中包含 `image_width`、`image_height`、`blocks` 和 `rotation`。块状态有 `ok`、`failed`、`skipped_no_vlm` 和 `skipped_seal`。框坐标是从左上角开始的 `[x1,y1,x2,y2]`。应用旋转时，坐标对应旋转后的页面，`total_angle` 以逆时针为正。字段抽取返回一个整页 `kie` 块，并在 `ocr.fields` 回传字段名。

### 查询和取消任务

提交返回 `ocr_<uuid>`、`Running` 和初始页数。用提交时的能力路径查询，`JOB_ID` 替换为返回的任务 ID。

```bash
curl --fail-with-body "$BASE_URL/v1/kie/jobs/$JOB_ID" -H "$AUTH"
curl --fail-with-body -X DELETE "$BASE_URL/v1/kie/jobs/$JOB_ID" -H "$AUTH"
```

每 1 至 2 秒查询一次，收到 `Success`、`Failed` 或 `Cancelled` 后停止。`pages_done` 是已保存页数，`pages_total` 为 `0` 表示尚未确定。`pages` 只含已完成的页，按原文页码排序。文档解析还会返回合并的 `markdown`，正文为空时省略。任务成功时仍可检查块级 `status`。取消会保留已完成页，已完成任务返回原终态。

每个服务实例共用一把调用密钥和一个任务空间，最多有 2 个活动任务。原件和结果存于 Docker 数据卷，提交后可查询 24 小时，重启后继续处理未保存的页。multipart 请求携带 `Idempotency-Key` 时返回 `400`。

## JEV 评分

将 PNG 或 JPEG 图片作为 `file` 上传，将非图片参数作为 `request` 表单字段传入。固定模型为 `MiniCPM-OCR-Jev`，`stream` 默认 `false`。以下示例对一张图片评分。

```bash
curl --fail-with-body "$BASE_URL/v1/chat/completions" -H "$AUTH" \
  -F 'file=@block.png' \
  -F 'request={"model":"MiniCPM-OCR-Jev","messages":[{"role":"user","content":"待评分的 OCR 文本"}]}'
```

`minicpm_ocr_jev.mode` 支持 `score`、`score_best` 和 `score_best_batch`。分类可选 `text`、`formula`、`table`。`score` 可通过 `threshold` 设置达标阈值。`score_best` 使用 `candidates`，`score` 和 `score_best_batch` 可通过 `items` 处理多个块。单次最多处理 64 个评分项或候选，单图最多 24 MiB，提交及评分项引用的图片总量各限 64 MiB。

多图按 `file` 字段的上传顺序从 0 编号。`messages[].content[]` 的图片片段使用 `{"type":"image_url","image_url":{"file_index":0}}`。评分项用 `image` 指定图片编号。自带渲染图时，`render_image` 用一个编号，`render_images` 用与候选等长的编号数组。单图且只有一条文本消息时，默认使用唯一上传的文件。

评分结果在 `choices[0].message.content`，是 JSON 字符串。`score` 读取 `results` 和 `summary`，选优读取 `best_index`、`best_text`、`scores` 和 `verdicts`。批量选优的 `results` 与输入 `items` 顺序一致。`scored` 表示有效评分。上游返回 `usage` 时，服务将其放在响应顶层。

## 错误与排查

| HTTP 状态 | 说明 |
| --- | --- |
| `400` / `413` / `422` | 检查文件、字段和大小 |
| `401` | 检查 API 调用密钥 |
| `404` | 检查模型、任务 ID 和任务的能力路径 |
| `429` | 等待活动任务结束后重试 |
| `5xx` | 检查上游服务与容器日志。响应头中的 `X-Request-Id` 可用于排查 |

`GET /health` 是 Docker 的进程探针，可直接调用。
