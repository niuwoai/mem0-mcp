# MuseRecall 离线运维

适用于 Linux 本地文件系统、Compose 的 local 卷和下述 systemd 布局。命令供获授权的运维人员在维护窗口逐段执行。使用可信发布包、加密磁盘和独占的私有工作目录。禁止在线恢复、覆盖已有目录、从未知快照加载本地向量库或将快照放入仓库。先在隔离主机演练。

## 原生安装

1. 在干净构建机解开已校验的版本包到 `/opt/muserecall/releases/<版本>-<Unix秒>`。以下命令从该目录执行。用非特权构建账号、Python 3.11、Node 和项目锁定的 Yarn。若网关单独提供依赖锁，必须一并安装。离线环境预先镜像已审核的轮子与 Yarn 缓存。

```sh
set -eu
python3.11 -m venv .venv
.venv/bin/python3.11 -m pip install -r mcp-server/requirements.lock
if test -f gateway/requirements.lock; then
  .venv/bin/python3.11 -m pip install -r gateway/requirements.lock
fi
.venv/bin/python3.11 -m pip check
.venv/bin/python3.11 -c 'import fastapi, uvicorn, qdrant_client, cryptography'
yarn --cwd console install --frozen-lockfile
yarn --cwd console build
test -s console/dist/index.html
```

2. 发布目录交由 root 持有、服务只读。首次安装在目标机创建两个无登录账号、两个独立数据根和私有配置目录。确认目标目录均未被占用。以下命令以管理员身份在已审核的发布目录执行。已有环境跳过初始化，保留原配置。`init` 独占创建文件，默认只生成管理员密码，`--encrypted` 同时生成可选的 Fernet 主密钥。启用前确认对应引擎版本支持 `MUSERECALL_PROVIDER_KEY`。通过密码管理器保管配置原件，勿输出到终端。

```sh
set -eu
umask 077
for role in gateway engine; do
  id "recall-$role" >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin --user-group "recall-$role"
done
install -d -m 0755 /var/lib/muserecall
install -d -m 0700 -o recall-gateway -g recall-gateway /var/lib/muserecall/access /var/lib/muserecall/access/store
install -d -m 0700 -o recall-engine -g recall-engine /var/lib/muserecall/memory /var/lib/muserecall/memory/store
install -d -m 0700 /etc/muserecall /var/backups/muserecall
.venv/bin/python3.11 -I deploy/recall/operations.py init --env /etc/muserecall/runtime.env --encrypted
.venv/bin/python3.11 -I deploy/recall/operations.py check-env --env /etc/muserecall/runtime.env
ln -sT "$PWD" /opt/muserecall/current
install -m 0644 deploy/recall/muserecall-*.service /etc/systemd/system/
systemd-analyze verify /etc/systemd/system/muserecall-{engine,gateway}.service
systemctl daemon-reload
systemctl enable --now muserecall-engine muserecall-gateway
```

3. `runtime.env` 仅接受单行 `名称=值`，避免引号、插值、空格和换行转义。管理员密码至少 20 位，推荐使用生成值。允许增补 `MUSERECALL_URL`、`MUSERECALL_LOCAL_BASES` 和 Compose 的 `MEM0_LLM_*`、`MEM0_EMBED_*` 模型三项。网关剔除模型密钥。主机须受信，禁止其他租户访问本地引擎。仅反代网关 `127.0.0.1:18765`，配置 HTTPS 和对应公开地址，禁用请求体和授权头日志。为 journald 设置容量与保留期，监控内存、CPU、磁盘与 inode，80% 告警。

4. 保持入口关闭。检查 `systemctl is-active muserecall-engine muserecall-gateway`、`ss -ltn`、网关 `/health`、本地引擎 `http://127.0.0.1:8765/live` 与 `/health`。首装通过受保护的本地入口登录配置模型，确认 ready、响应版本、界面版本和发布包一致，验证 MCP 工具发现、已知查询及越权拒绝后放流。

## 离线双卷备份

准备独立、权限 0700 的加密备份盘。工具要求已初始化的历史库、Qdrant 的 `mem0_mcp` 集合与权限数据库。首次未配置模型的空部署应保留完整冷副本，不能将缺库状态标为验证通过。备份前留足两份数据副本及内存，记录版本、镜像摘要、原生发布目录、unit 文件与凭据保管版本。每次保留原包和匹配快照，至少三版，不自动清理。

在 Bash 中从相同版本源码根运行。`VERSION` 取实际运行版本。禁止使用 `set -x`。配置文件须为执行用户所有、0600、位于卷外，与部署实际使用的内容完全一致。禁用同名 shell 环境覆盖。另行加密托管原配置，快照只记录其 SHA-256。卷内 `providers.json` 可能含明文，须对整份备份加密并异地保存。

```sh
set -eu
umask 077
ops() { .venv/bin/python3.11 -I deploy/recall/operations.py "$@"; }
ENV_FILE=/etc/muserecall/runtime.env
ops check-env --env "$ENV_FILE"
SNAP=/var/backups/muserecall/${VERSION:?}-$(date +%s)
```

关闭入口，停掉所有写入者，再选择一种布局。Compose 使用实际项目名，以下为默认值。仅适用于 Linux 宿主机本地卷，确认卷挂载点与容器实际挂载一致，其他驱动先用其原生离线快照导出到独立目录。

```sh
docker compose --env-file "$ENV_FILE" stop engine gateway
ACCESS=$(docker volume inspect -f '{{.Mountpoint}}' muserecall_access)
MEMORY=$(docker volume inspect -f '{{.Mountpoint}}' muserecall_memory)
test -z "$(docker ps -q --filter volume=muserecall_access --filter volume=muserecall_memory)"
```

```sh
systemctl stop muserecall-gateway muserecall-engine
ACCESS=/var/lib/muserecall/access
MEMORY=/var/lib/muserecall/memory
```

使用两个完整根目录，包含 `access/store/access.sqlite3`、目录、授权、审计、导出、`memory/store/history.db`、`memory/store/qdrant`、`memory/providers.json` 及其他卷内文件。显式 `--offline` 由操作员确认停写，工具另检查本地向量库锁与复制前后清单。它不能发现所有外部写入者。

```sh
SUM=$(ops backup --offline --version "$VERSION" --env "$ENV_FILE" --access "$ACCESS" --memory "$MEMORY" --target "$SNAP")
ops verify --source "$SNAP" --sha256 "$SUM" --env "$ENV_FILE"
```

将 `SUM` 存入独立受保护记录，复验时从该记录获取。清单摘要只保证与受信记录一致。清单包含 Unix 秒、版本、文件摘要、目录结构和点数。校验在临时副本上运行 SQLite 完整性、外键与向量库打开计数检查。凭据指纹仅核对文件一致性，须另行验证模型配置可解密。失败时保留现场，禁止使用残留目录，排障后另取新路径。定期自动安排维护窗口，备份或复验非零退出立即告警，每季度演练恢复。

## 恢复、升级与回滚

1. 在隔离主机禁用外连和生产入口，提供匹配的配置、发布包和可信摘要。备份目录的父目录须允许创建临时副本。目标须完全不存在。恢复后保持原快照不变。

```sh
RESTORED=/var/lib/muserecall-restore-$(date +%s)
ops restore --source "$SNAP" --sha256 "$SUM" --env "$ENV_FILE" --target "$RESTORED"
```

2. 原生环境仅对刚恢复的 `access`、`memory` 目录分别递归设属主为 `recall-gateway:recall-gateway`、`recall-engine:recall-engine`。在无旧数据的隔离主机将它们放到上述标准路径。Compose 则使用独立项目名与全新空卷，将对应目录内容连同隐藏文件复制到各自空卷，按发布镜像 UID/GID 设置权限（基线为 10001:10001）。切勿把整个快照挂到服务，勿复用线上卷。用匹配镜像和隔离端口启动。核对分组、计数、抽样正文摘要、历史、管理员登录、已撤销令牌、分组权限与模型配置。离线模拟模型无法证明真实服务商可用。
3. 升级前保存当前发布目录、配置、服务单元、镜像和已验证快照。用恢复副本试运行新版本，让启动迁移仅作用于副本。切换前保持停写，验证通过后再切入口。发现问题立即关闭入口、停止候选服务，保留失败副本。原生在原主机保持旧数据未动时，通过 `ln -sT "$OLD_RELEASE" /opt/muserecall/rollback-link` 和 `mv -T /opt/muserecall/rollback-link /opt/muserecall/current` 切回已确认的旧符号链接目标，恢复配套 unit 和配置，执行 `systemctl daemon-reload` 与 `systemctl start muserecall-engine muserecall-gateway`。Compose 使用旧项目目录、匹配的配置和未写入的旧卷执行 `docker compose --env-file "$ENV_FILE" up -d --no-build --pull never`。旧库若已迁移，则按步骤 1、2 在另一隔离实例恢复旧包与旧快照，禁止直接降库。放流后已有新写入时须先核对差异并获批准，防止丢失写入或复活已撤销令牌。

## 旧单令牌迁移

仅支持同一 Mem0 集合和兼容历史库。先停旧服务、封存旧程序、旧数据和独立的旧配置，记录模型与向量维度。将旧 `data` 目录完整复制为新私有暂存目录的 `store`，同级放置原模型配置（如有），禁止复制旧令牌、旧环境或其他用户文件。生成独立的新管理员配置，已有加密模型配置必须保留匹配主密钥。用新配置运行 `ops backup --offline --legacy --memory "$STAGING" --env "$ENV_FILE" --version "$VERSION" --target "$SNAP"`，独立记录输出摘要后按上节恢复。恢复产生空的 `access/store`，网关首次启动建立授权库。

按客户端重新签发最小权限令牌，逐一设置默认分组和期限，安全交付一次性明文。验证旧 Bearer 被拒、新值仅能访问授权分组，完成已知查询后再切换客户端，移除旧凭据并停用旧入口。失败则隔离候选、恢复封存的旧运行环境，旧共享令牌先轮换，避免回滚重新开放历史授权。

### 切换和回滚验收

1. 保持外部写入暂停，在隔离网络用旧客户端写入一条合成记录。用同一分组的列表工具读取，记录条数和正文摘要。停止旧网关后再停止旧引擎。
2. 从离线快照恢复到独立目录，先启动候选引擎，再启动网关。检查管理员状态和模型维度。旧令牌应返回 401，新令牌读取原分组成功，读取未授权分组应返回 403。在候选副本写入另一条可区分的合成记录。
3. 停止候选网关和引擎，保留候选卷。使用原版本的服务单元、原程序、匹配配置和封存的原卷启动旧引擎与网关。用旧版客户端验证第一条存在、第二条不存在。实际恢复对外访问前轮换旧共享凭据，并逐个重新配置客户端。
4. 已接收真实写入时，旧卷不含切换后的新增记录。必须先保全两份数据，核对差异并确定补录方案，禁止直接回切丢弃新写入。
