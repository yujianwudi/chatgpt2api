# 部署与升级

状态：当前

本项目的发布镜像默认是 `ghcr.io/yukkcat/chatgpt2api:latest`。标准 Compose 将服务暴露在 `3000` 端口，使用 `chatgpt2api-runtime` 命名卷保存可更新的应用运行目录，并单独挂载本地 `data/` 和 `config.json`。运行时配置和数据不应提交到 Git。

## Docker 部署

```bash
git clone https://github.com/yukkcat/chatgpt2api.git
cd chatgpt2api
cp .env.example .env
# 将 .env 中的 CHATGPT2API_AUTH_KEY=your_secret_key_here 替换为私有密钥。
test -f config.json || printf '{}\n' > config.json
docker compose up -d
```

镜像中的 `/opt/chatgpt2api` 是只读应用种子，`/app` 是受管运行目录。首次启动或镜像版本变化时，入口脚本会用镜像种子刷新 `/app`，再按锁文件同步 Python 依赖；同一镜像正常重启时会保留控制台在线更新后的运行版本。业务数据始终留在独立的 `data/` 挂载中。

### 本地 PostgreSQL 18

需要由 Compose 一并运行 PostgreSQL 时，在 `.env` 中设置数据库密码：

```dotenv
POSTGRES_PASSWORD=replace_with_a_strong_password
```

然后同时加载基础 Compose 和 PostgreSQL overlay：

```bash
docker compose -f docker-compose.yml -f docker-compose.postgres.yml up -d
```

`docker-compose.postgres.yml` 使用官方 `postgres:18-alpine` 镜像，等待数据库健康后再启动应用，并将数据持久化到 `chatgpt2api-postgres-data` 命名卷。数据库端口默认不暴露到宿主机。

`POSTGRES_PASSWORD` 会同时用于初始化数据库和构造 `DATABASE_URL`，因此请仅使用 URL 安全字符（字母、数字、下划线或连字符），不要在两个位置分别编码密码。
启用该模式后，后续启动、升级、查看状态和停止服务都应同时指定这两个 Compose 文件。

查看状态与日志：

```bash
docker compose -f docker-compose.yml -f docker-compose.postgres.yml ps
docker compose -f docker-compose.yml -f docker-compose.postgres.yml logs -f postgres app
```

`.env` 中的 `CHATGPT2API_AUTH_KEY` 优先于 `config.json` 的 `auth-key`。若要使用 `config.json`，先删除或注释 `.env` 中的该值，再填写 `auth-key`。

默认地址：

- 控制台：`http://localhost:3000`
- API：`http://localhost:3000/v1`

也可以使用仓库安装脚本：

```bash
curl -fsSL https://raw.githubusercontent.com/yukkcat/chatgpt2api/main/deploy/install.sh | sudo bash
```

安装脚本会明确询问 Application Database：

- SQLite 本地文件（默认）
- PostgreSQL 18 本地容器（Docker 模式）
- 已有 PostgreSQL URL

选择本地 PostgreSQL 时，脚本会自动生成并保存数据库密码，下载 `docker-compose.postgres.yml`，再与主 Compose 一起启动。重复运行安装脚本会复用已有密码。`CHATGPT2API_THREAD_TOKENS` 默认是 `120`，表示后端同步工作线程的并发容量，只要求正整数且不设置人为最高值；账号、代理和上游服务仍分别执行自己的并发限制。

### 健康检查与局部超时

- `GET /version` 只表示进程能处理内存请求。用 `GET /readyz` 检查最近一次后台探测的结果：200 为就绪，503 为未就绪。响应禁止缓存，不包含线程、配置或业务信息。
- 每轮结束后间隔 2 秒，探测默认工作线程和状态锁。等候线程额度最多 1 秒，获得线程后尝试状态锁最多 0.5 秒，不读业务数据，也不调用上游。连续 4 次失败才暂停受影响路由的新提交，返回 503 和 `Retry-After: 5`。下一次探测成功后重新接收。不主动取消或重放已经受理的请求。
- 构建镜像时会将 `deploy/healthcheck.py` 安装为 `/usr/local/bin/chatgpt2api-healthcheck.py`，依次检查版本、就绪状态和首页应用标记。每 15 秒检查一次，启动宽限期为 120 秒，单次总超时 8 秒，连续 3 次失败标为 `unhealthy`。该状态本身不会触发 Docker 自动重启。
- 更换镜像后，须确认受管目录 `/app` 已包含本次应用代码。相同版本的镜像不会自动刷新旧运行卷。若自定义 Compose 仍用 `/version` 覆盖镜像健康检查，应移除旧覆盖并重建应用容器，或在新镜像上改用下面的探针命令。仅重启不会更新检查配置。回退时使用与应用版本匹配的探针。

在使用新镜像的环境验证：

```bash
docker compose exec -T app python -I -B /usr/local/bin/chatgpt2api-healthcheck.py
docker compose ps app
docker compose logs --since 15m app
```

若首页能打开但就绪检查失败，先看 `runtime_stalled` 的原因、工作线程容量、排队数和脱敏栈摘要（持续异常时最多每分钟一次）。`worker_pool` 表示未及时取得工作线程，`state_lock` 表示取得线程后未及时取得锁，`probe_error` 表示探测执行异常。结合 `image_result_lock_slow` 的等待和持锁毫秒数以及数据库阻塞情况判断原因。恢复事件为 `runtime_recovered`。保留诊断后再决定是否人工重启；不要仅凭超时重投未确认结果的任务。

### Real-CUGAN 图片超分

从 [Real-CUGAN 官方发布页](https://github.com/nihui/realcugan-ncnn-vulkan/releases/tag/20220728)
下载与运行环境匹配的发行包，将可执行文件、同目录的运行库（如有）和 `models-se/`
一起解压。五档分别读取 `up2x-conservative`、`up2x-no-denoise`、
`up2x-denoise1x`、`up2x-denoise2x`、`up2x-denoise3x` 的 `.param` 和
`.bin` 文件。Linux 下给可执行文件添加执行权限。
使用容器部署时，将解压后的目录只读挂载到容器，并设置可执行文件路径。

```yaml
services:
  app:
    volumes:
      - /opt/realcugan:/opt/realcugan:ro
    environment:
      REALCUGAN_EXECUTABLE: /opt/realcugan/realcugan-ncnn-vulkan
```

将上面的配置保存为 Compose override，和现有 Compose 文件一同加载。Dockerfile
提供 Linux 所需的 Vulkan loader 和 OpenMP 运行库。直接运行源码时，请在运行环境
安装这两个库（Debian / Ubuntu 对应 `libvulkan1` 和 `libgomp1`），并先在
`scripts/image_upscale` 执行 `npm ci --omit=dev` 安装 Sharp。可执行文件已经在
`PATH` 中时，可以省略 `REALCUGAN_EXECUTABLE`。

Real-CUGAN 默认使用 CPU。需要 Vulkan GPU 推理时，确认程序可以访问设备，再将
`REALCUGAN_GPU_ID` 设为程序枚举的非负设备编号。装好程序和模型后，在「设置 →
基础配置 → 图片放大」开启放大并选择 Real-CUGAN 档位。轻度、中度、强降噪档在
一次 2× 超分推理中同步降噪；请求中的 `size` 指定最终画布。调用日志详情显示实际
使用的档位及回退原因。可将引擎切回 Sharp 或 Pillow。

## 本地开发

后端：

```bash
git clone https://github.com/yukkcat/chatgpt2api.git
cd chatgpt2api
uv sync
uv run main.py
```

Vue 控制台：

```bash
cd web-vue
npm install
npm run dev
```

前端开发服务器默认使用 Vite 端口；后端仍读取项目根目录的 `config.json` 和 `data/`。

## 存储边界

`DATABASE_URL` 选择 Application Database；未设置时使用
`data/chatgpt2api.db`。支持 SQLite 与 PostgreSQL 18，不再通过
`STORAGE_BACKEND` 选择 JSON、Git 或账号专用数据库。

选择数据库不是旧数据迁移操作，不会自动导入 JSON、JSONL、Git 或旧账号
SQLite 文件。图片文件及其相关索引仍按图片存储边界管理。完整边界见
[`storage-architecture.md`](storage-architecture.md)。

## 升级

应用启动时会自动执行尚未应用的版本化 Schema 迁移。结构变更与迁移版本记录
在同一事务内提交；失败时回滚并中止本次初始化。迁移期间可能等待数据库锁，
升级时应先停止旧版本实例，再启动新版本。当前 AT 结构迁移的行为见
[`storage-architecture.md`](storage-architecture.md#数据库选择与切换)。

升级前先在系统设置中执行一次 R2 备份，并确认状态为成功。备份归档始终包含
Application Database：SQLite 使用 `data/application-database.sqlite3`，PostgreSQL
使用 `data/application-database.pgdump`。图片任务记录、PPT / PSD 文件和图片目录
按备份设置选择；外部 WebDAV 仍需独立备份。

未配置 R2 时，应先停止服务再备份。SQLite 可以在停服后复制 `data/chatgpt2api.db`；
PostgreSQL 必须使用 `pg_dump --format=custom`，不能用 `tar data/` 代替数据库备份。
`config.json` 只保留 `auth-key` 等启动配置，也应单独保存：

```bash
pg_dump --format=custom --no-owner --no-privileges "$DATABASE_URL" \
  > backups/chatgpt2api-$(date +%Y%m%d-%H%M%S).pgdump
```

本地 PostgreSQL Compose 可直接在数据库容器内导出：

```bash
docker compose -f docker-compose.yml -f docker-compose.postgres.yml exec -T postgres \
  sh -c 'pg_dump --format=custom --no-owner --no-privileges \
  -U "$POSTGRES_USER" "$POSTGRES_DB"' \
  > backups/chatgpt2api-$(date +%Y%m%d-%H%M%S).pgdump
```

### 控制台在线更新

使用当前标准 Compose 部署时，版本弹窗可直接启动在线更新。后端负责下载发布包、校验 SHA-256 与更新清单、替换运行文件、同步依赖和安排容器重启；前端只展示后端任务，刷新页面或重启完成后仍可恢复任务结果。文件或依赖同步失败时会恢复旧文件，并按旧锁文件重新同步依赖。

源码运行和没有挂载受管 `/app` 运行目录的旧容器不会显示“立即更新”，只会给出 Git 或镜像升级提示。首次切换到受管运行目录时，应先更新仓库中的 Compose 文件，再执行一次镜像升级：

```bash
git pull --ff-only
docker compose pull
docker compose up -d
```

不要把 `/app` 运行时卷当作业务备份；它可以从发布镜像重新创建。不要使用 `docker compose down -v` 执行普通升级，因为该命令还会删除 Compose 管理的命名卷。

### 命令行升级

镜像部署升级：

```bash
docker compose pull
docker compose up -d
```

本地 PostgreSQL Compose 部署升级：

```bash
docker compose -f docker-compose.yml -f docker-compose.postgres.yml pull
docker compose -f docker-compose.yml -f docker-compose.postgres.yml up -d
```

镜像部署固定或回退版本时，在 `.env` 设置 `CHATGPT2API_IMAGE=ghcr.io/yukkcat/chatgpt2api:<tag>`，再执行对应的 `pull` 与 `up`。镜像版本变化后，入口脚本会用该镜像刷新受管运行目录；Git 检出标签只影响源码运行，不会改变 Compose 使用的镜像版本。升级后检查：

```bash
docker compose ps
docker logs -f chatgpt2api
```

## 回滚与维护

先停止对应 Compose，再恢复经过验证的代码 / 镜像和备份数据；不要在运行时直接覆盖 `data/`。常用命令：

```bash
docker compose restart
docker compose down
```

`docker image prune` 只清理未使用镜像，不会替代数据备份。
