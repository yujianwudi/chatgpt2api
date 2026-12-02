# 部署与升级

状态：当前

本项目的发布镜像默认是 `ghcr.io/yukkcat/chatgpt2api:latest`。标准 Compose 将服务暴露在 `3000` 端口，使用 `chatgpt2api-runtime` 命名卷保存可更新的应用运行目录，并单独挂载本地 `data/` 和 `config.json`。运行时配置和数据不应提交到 Git。

## Docker 部署

```bash
git clone https://github.com/yukkcat/chatgpt2api.git
cd chatgpt2api
cp .env.example .env
# 使用 openssl rand -hex 32 生成密钥，并填入 .env 中的 CHATGPT2API_AUTH_KEY。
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

`.env` 中的 `CHATGPT2API_AUTH_KEY` 优先于 `config.json` 的 `auth-key`。若要使用 `config.json`，先删除或注释 `.env` 中的该值，再填写 `auth-key`。应用要求至少 16 个字符并拒绝已知示例值。升级前轮换不符合要求的现用密钥。

图生图的同步与异步入口在读取时累计实际请求体大小。JSON 上限 136 MiB，multipart 上限 104 MiB，URL 编码表单上限 1 MiB。图片和遮罩解码后合计上限 100 MiB。单进程最多同时接收和准备两个请求，接收超过 90 秒返回 `408`，请求体超限返回 `413`。在反向代理也设置请求体上限和上传超时，尤其是启用了请求缓冲的部署。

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

R2 备份在权限受限的临时目录逐步生成数据库快照、压缩归档和加密副本，再以文件流上传。为快照和两个归档副本预留临时磁盘空间。加密默认为开启，已显式保存的设置继续生效。使用加密时，在系统设置配置并单独保管备份口令。上传对象的 `sha256` 元数据用于下载后的完整性核对。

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

标准 Compose 可通过 `CHATGPT2API_UPDATE_REPOSITORY` 启用在线更新。留空时控制台提示使用部署工具升级。需要在线更新的分叉应填自己的 GitHub `owner/repo`。后端只接受该仓库同一发布标签下的更新包和校验文件，再验证 SHA-256 与清单。文件或依赖同步失败时会恢复旧文件，并按旧锁文件重新同步依赖。

“立即更新”要求受管 `/app` 运行目录。源码和普通容器应使用 Git 或镜像升级。首次切换到受管运行目录时，先更新 Compose 文件，再执行镜像升级。

```bash
git pull --ff-only
docker compose pull
docker compose up -d
```

不要把 `/app` 运行时卷当作业务备份；它可以从发布镜像重新创建。不要使用 `docker compose down -v` 执行普通升级，因为该命令还会删除 Compose 管理的命名卷。

### 命令行升级

先暂停入口的新任务提交，并等待监控中的活动请求和 Studio 待处理任务结束。停机前记录当前镜像摘要和提交 SHA，保留旧镜像与业务备份。标准 Compose 为终止信号留出 5 分钟，活动图片任务可在此期间写入结果，尚未开始的任务会标记为中断。Studio 中断提示会引导用户检查已保存结果再手动提交。

镜像部署升级命令

```bash
docker compose pull
docker compose up -d
```

本地 PostgreSQL Compose 部署升级命令

```bash
docker compose -f docker-compose.yml -f docker-compose.postgres.yml pull
docker compose -f docker-compose.yml -f docker-compose.postgres.yml up -d
```

镜像部署固定或回退版本时，在 `.env` 设置可信镜像的标签或摘要，再执行对应的 `pull` 与 `up`。升级后核对 `/version`、运行的镜像摘要、管理路由和数据库迁移记录。确认后恢复新任务入口。

```bash
docker compose ps
docker logs -f chatgpt2api
```

### 验证备份可恢复

1. 将备份下载到权限受限的临时目录。如对象有 `sha256` 元数据，核对下载文件的 SHA-256。加密归档使用原备份口令和 `openssl enc -d -aes-256-cbc -pbkdf2 -md sha256` 解密。可由 OpenSSL 交互读取口令。
2. 用 `tar -tzf` 检查归档成员。把 SQLite 快照解到隔离目录，运行 `PRAGMA integrity_check`。PostgreSQL 使用与源服务器相同主版本的客户端工具，先执行 `pg_restore --list`，再用 `pg_restore --exit-on-error --no-owner --no-privileges` 导入隔离空库。
3. 用隔离应用实例核对关键业务记录、任务索引和下载样本，记录备份时间、恢复耗时和结果。仅恢复 WebDAV 元数据的应用仍需要独立恢复外部图片文件。

## 回滚与维护

先停止应用并验证旧版本与当前数据库结构兼容。兼容时回退应用镜像和运行目录即可保留升级后的业务写入。必须恢复数据库备份时，先另存当前数据并评估备份之后的写入，再执行恢复。验证服务与记录后恢复入口。
