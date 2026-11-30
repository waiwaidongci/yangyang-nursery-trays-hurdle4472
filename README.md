# 苗圃周转育苗盘跨区调拨

青箬苗圃三分区日配料组的纯后端工作流。每天闭棚盘点可回用育苗盘和次日移栽单。低峰连续几天不缺盘，交叉排苗会突然出现较大缺口，旧台账以周均值装车，常在用不到的分区卸盘。把逐日发生短缺的概率、发生后的估计盘数和受共享存量约束的调拨建议交接给发料员。

## 本机启动

```bash
cp .env.example .env
python3 -c 'import pathlib,secrets; p=pathlib.Path(".env"); s=p.read_text(); p.write_text(s.replace("replace-with-a-random-string-of-32-or-more-characters",secrets.token_hex(32))); p.chmod(0o600)'
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18294/healthz
curl --fail http://127.0.0.1:18294/api/workflow
```

直接访问 API 使用端口 19294，通过网关使用 18294，PostgreSQL 映射至 17794。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `qingruo-tray-rotation-60d.csv` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-nursery-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/nursery-tray-balances` 定位 `qingruo-tray-rotation-60d.csv`。自有批次通过 `POST /api/nursery-tray-balances` 以名称和 JSON 行导入。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。该结果的 `handoff.review_ids` 列出待复核项。
5. 审核员检查 两部时序短缺模型（Logistic + 位移 Poisson） 指标 `holdout_expected_trays_mae`。门槛为 ≤ 4.5，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

登录请求样例

```bash
curl --fail http://127.0.0.1:18294/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-nursery-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 容量约束交接

审批通过后，`GET /api/runs/{id}/release/tray-transfer-allocation?capacity=5` 生成本班次计划。
容量接受 0–500 的整数。容量为 0 时交接项为空，同时保留本批的需求摘要。下游可用返回的输入 SHA-256 定位源批次。

### 育苗盘日调拨

用 `qingruo-tray-rotation-60d.csv` 核对三个分区规格的移栽需盘量、实盘可用量与闭棚短缺数。示例保留 54 个完工日及 6 个计划日。计划日的 `shortage_trays` 填零，预测字段只用排苗计划数、可用盘数、池别和周内周期。不同分区必须共享连续日历和同一实绩截止日，重复或缺漏日需补录。

模型在实绩的最后 12 天前拟合 Logistic 短缺概率，并仅用已经发生短缺的行拟合 Poisson 正短缺数量减一。预测期望盘数为两部分相乘，留出窗评估期望盘数 MAE 和发生概率 Brier 分数，另列各池训练均值的基线 MAE。所有已知日复拟合后交付计划日结果。训练不足 30 个日历日、拟合窗内无短缺和有短缺任一类不足 8 条或正短缺量全相同时，作业要求补录。

审批之后，发料员提供共享缓冲位可调拨盘数 `capacity`。到达阈值的需求按日期、短缺概率及预估量分配，允许为最后一组发出部分盘数。阈值上下 0.1 的项目先复点，发料员可取到复点编号、按池分配及剩余共享盘数。以小于需求的容量验证尾单可部分发料，以 `capacity=0` 检查无分配且未满足盘数完整保留。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `day` | 0–10000 |
| `pool` | 类别字符串 |
| `planned_trays` | 0–500 |
| `ready_trays` | 0–500 |
| `shortage_trays` | 0–300 |
| `observed` | 0–1 |

调优字段为 `reserve_probability`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛和样本。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。

本地开发可在宿主机运行 Python 3.11。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
