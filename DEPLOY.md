# Amane 启动与停止（u01）

本页记录 u01 上现行部署的启动、检查与停止步骤, 以及仓库通用文档中的对应入口.

## 现行部署

| 项目 | 值 |
|------|----|
| 部署 worktree | `/data/u01/workspace/amane-p6` (分支 `main`) |
| 启动入口 | `.venv/bin/python -m amane.server` |
| 监听地址 | `0.0.0.0:8000` |
| 数据目录 | `/data/u01/apps/amane/data` |
| 日志目录 | `/data/u01/apps/amane/data/logs` |
| Web 地址 | `http://<REDACTED>:8000` (本机 `http://localhost:8000`) |

工作目录的 `.env` 提供 `AMANE_TOKEN` 与 `AMANE_SAFE_DIRS`; `AMANE_DATA_DIR`、`AMANE_LOG_DIR`、`AMANE_HOST`、`AMANE_PORT` 由启动命令传入. `AMANE_HOST` 与 `AMANE_PORT` 只读取真实环境变量, 不能写入 `.env`. 当前为手动启动, 不设置 `AMANE_SUPERVISED`; 在无监督环境中设置该变量后, 点击「重启服务器」会使服务退出且不再恢复.

## 启动

先确认 8000 端口没有监听, 避免启动第二份服务:

```bash
ss -tlnp 2>/dev/null | grep ':8000\b' || echo 'port 8000 free'
```

启动:

```bash
cd /data/u01/workspace/amane-p6
setsid env \
  AMANE_DATA_DIR=/data/u01/apps/amane/data \
  AMANE_LOG_DIR=/data/u01/apps/amane/data/logs \
  AMANE_HOST=0.0.0.0 \
  AMANE_PORT=8000 \
  nohup .venv/bin/python -m amane.server \
  > /dev/shm/amane_start_$(date +%m%d).log 2>&1 < /dev/null &
```

启动需要数秒. 就绪与进程检查:

```bash
curl -sf http://localhost:8000/api/health
curl -s -o /dev/null -w '%{http_code}\n' http://localhost:8000/
ss -tlnp 2>/dev/null | grep ':8000\b'
ps -eo pid,args | grep '[p]ython -m amane.server'
```

- `/api/health` 返回 200 与版本号 (如 `{"status":"ok","version":"0.30.0"}`); SPA `/` 返回 200.
- `ss` 的 `pid=` 与 `ps` 中的服务进程应为同一个, 且只有一个 `python -m amane.server` 进程.
- 启动日志在 `/dev/shm/amane_start_<月日>.log`; 应用日志为 `/data/u01/apps/amane/data/logs/app.log`, 其中出现 `amane service ready` 即启动完成. `app.log` 的时间戳为 UTC (本地 = UTC+8).

## 停止

按 8000 端口的监听进程取 PID 并发送 `SIGTERM`:

```bash
pid=$(ss -tlnp 2>/dev/null | grep ':8000\b' | grep -o 'pid=[0-9]*' | head -1 | cut -d= -f2)
echo "owner=$pid"
kill -TERM "$pid"
```

等待退出并确认端口释放:

```bash
for i in $(seq 1 15); do
  kill -0 "$pid" 2>/dev/null || break
  sleep 1
done
ss -tlnp 2>/dev/null | grep ':8000\b' || echo 'port 8000 free'
```

- 不要用 `pgrep -f "amane.server"` 取 PID: 该模式会命中 ZCode 的包装 bash 命令行, 可能终止错误进程, 并造成旧进程继续占用 8000 端口、新进程同时启动的双 worker 状态.
- `SIGTERM` 走优雅关停: 停止 worker 与调度器, 将仍在运行的任务标记为 `FAILED` (错误信息 `Task marked as failed due to application restart`), 退出服务进程. 等待退出后再启动新进程.
- 停止后确认 `ss` 无 8000 监听且没有 `python -m amane.server` 进程.

## 更新前端后的重启

前端产物由服务所在 worktree 的 `web/dist` 直接提供, 在其它 worktree 构建不会更新当前服务. 修改前端后:

```bash
cd /data/u01/workspace/amane-p6/web && pnpm build
```

随后按「停止」与「启动」步骤重启. 只有 hashed 资产换名后才无需重启; 常规前端改动需要重新构建并重启.

## 仓库通用方式

- **源码开发**: `just dev` 同时启动 API (`localhost:8000`) 与 Vite (`localhost:5173`), 前台运行, `Ctrl+C` 停止. 就绪检查为 `http://localhost:8000/api/health` 与 `http://localhost:5173/`.
- **源码生产**: `just start` 先构建前端再前台启动 `python -m amane.server`, `Ctrl+C` 停止.
- **Docker**: `docker compose up -d` 启动, `docker compose stop` 停止, `docker compose down` 停止并删除容器. u01 上 `/data/u01/apps/amane/compose.yaml` 为遗留部署配置, 当前服务使用源码方式, 不要与 8000 端口的源码服务同时运行.
- **桌面版**: 菜单栏 / 托盘「退出 Amane」先请求服务正常停止再退出应用.

## 仓库文档现状

- 启动步骤见 `docs/user/index.md` 的「安装」一节, 按桌面版、Docker、源码分别说明; 端口与访问地址见 `docs/user/clients.md`.
- 停止服务没有独立章节, 仅在 `docs/user/clients.md` (桌面菜单「退出 Amane」)、`docs/user/configuration.md` (更换 Token、备份)、`docs/user/faq.md` (数据迁移与备份) 中零散出现; Docker 的停止命令与源码模式的 `Ctrl+C` 未在用户文档中说明.
- 优雅关停的实现说明见 `docs/dev/architecture.md` 与 `docs/dev/task-system.md`.
