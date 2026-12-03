# 会员空间平台 · 参观预约数据表（S4-SITE-024）

官网 / 小程序 / 前台三个渠道的参观预约数据层：可约时段、预约单、预约号分配、容量防超卖、手机号加密存储与状态流转，附 Alembic 迁移、REST 接口与 124 项测试。

所有数据均为虚构（「示例会所」「示例科技（虚构）」「张三」「13800000001」），仓库内不含任何真实个人信息、企业名称或客户名称。

## 1. 技术栈

| 层 | 选型 |
| --- | --- |
| 语言 | Python 3.11+（类型标注 + `StrEnum` + `slots` dataclass） |
| Web | FastAPI 0.115 + Pydantic v2 |
| ORM | SQLAlchemy 2.0（2.0 风格 `Mapped`/`mapped_column`） |
| 迁移 | Alembic 1.14 |
| 数据库 | PostgreSQL 16（生产，已实测）；SQLite 3.45（零依赖本地复现） |
| 加密 | `cryptography` 的 AES-256-GCM + HKDF-SHA256 + HMAC-SHA256 |
| 测试 | pytest 8.3 + FastAPI TestClient（httpx） |

未引入任何向境外发送数据的第三方 SDK；无遥测、无外部 SaaS 依赖。

## 2. 一条命令跑通全部测试

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:SITE_PII_KEY = (python -c "import base64,os;print(base64.urlsafe_b64encode(os.urandom(32)).decode())")
python -m pytest
```

真实输出（SQLite，零依赖路径，见 `docs/evidence/pytest-sqlite.txt`）：

```
123 passed, 1 skipped, 1 warning in 6.61s
```

跳过的那 1 项是「PostgreSQL 实库迁移」用例（`test_postgres_migration_upgrade_and_downgrade`），只在 `TEST_DATABASE_URL` 指向 PostgreSQL 时运行。

### 2.1 在 PostgreSQL 16 上跑同一套用例

```powershell
$env:TEST_DATABASE_URL = "postgresql+psycopg://app:<password>@127.0.0.1:5432/site_visit"
python -m pytest
```

真实输出（PostgreSQL 16.16 + pgvector 0.8.7，见 `docs/evidence/pytest-postgres16.txt`）：

```
124 passed, 1 warning in 157.39s (0:02:37)
```

`tests/conftest.py` 会在该库里建独立 schema `clawhunt_3069_test`（迁移用例另用 `clawhunt_3069_mig`），用例结束后 `DROP SCHEMA ... CASCADE`，不会碰库里其他对象。跑得慢是因为测试连接走 SSH 隧道。

## 3. 启动服务

```powershell
$env:SITE_PII_KEY = "<32 字节密钥的 urlsafe base64 或 64 位十六进制>"
$env:DATABASE_URL = "postgresql+psycopg://app:<password>@<host>:5432/site_visit"
alembic upgrade head
uvicorn app.main:app --port 8000
```

`SITE_PII_KEY` 缺失时进程起不来（`ConfigError`），不会带病运行，也不会退化成明文存储。

## 4. 目录结构

```
app/
  config.py                 运行期配置：只从环境变量读，缺密钥即抛错
  db.py                     引擎/会话工厂；SQLite WAL + 写锁重试，PG 直连
  main.py                   FastAPI 组装 + 错误码到 HTTP 状态映射
  schemas.py                Pydantic 出入参（含手机号、人数、备注校验）
  api/
    deps.py                 依赖注入：Session、PiiCipher
    routes.py               /api/v1 路由
  crypto/pii.py             手机号 AES-256-GCM 加密、HMAC 盲索引、令牌哈希
  domain/booking_state.py   状态机常量表 + 纯函数 transition()
  models/
    base.py                 DeclarativeBase、命名约定、统一业务字段
    visit.py                visit_slot / visit_booking / visit_booking_no_seq
  services/
    booking.py              容量占用与释放、建单、流转、核销、改约
    booking_no.py           预约号取号（单条 upsert 原子自增）
alembic/versions/0001_visit_booking.py   建表迁移（含全部 CHECK 与索引）
docs/field-dictionary.md    字段字典（工单要求交付物）
docs/evidence/              真实测试输出（SQLite / PostgreSQL 16 各一份 + 逐用例明细）
tests/                      conftest / support / 六个用例文件（124 项）
```

## 5. 接口一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/v1/health` | 健康检查 |
| POST | `/api/v1/visit-slots` | 创建可约时段（同站点同窗口重复创建返回 409 `duplicate_slot`） |
| GET | `/api/v1/visit-slots?site_id=&date=&only_available=` | 查询可约时段（含 `remaining`） |
| POST | `/api/v1/visit-slots/{slot_id}/capacity` | 调整容量；小于已占用组数返回 409 `capacity_below_booked` |
| POST | `/api/v1/visit-bookings` | 提交预约；返回预约号、核销码、管理令牌、脱敏手机号 |
| GET | `/api/v1/visit-bookings/{booking_no}` | 查询预约单（手机号始终脱敏） |
| POST | `/api/v1/visit-bookings/{booking_no}/transition` | 状态流转；`checked_in` 需带 `verify_code` |
| GET | `/api/v1/visit-bookings/{booking_no}/allowed-next` | 当前状态允许流转到的状态列表 |

错误码（响应体 `code` 字段）：`validation_error`→422、`slot_not_found`/`booking_not_found`→404、`slot_full`/`slot_closed`/`capacity_below_booked`/`duplicate_booking`/`duplicate_slot`/`illegal_transition`→409、`verify_code_mismatch`→400、`constraint_conflict`→409。

## 6. 验收标准对照

### AC1：非法状态流转必须抛异常

- 实现：`app/domain/booking_state.py:64` 的 `ALLOWED_TRANSITIONS` 常量表（8 条允许边）、`:60` 的 `TERMINAL_STATUSES`、`:118` 的纯函数 `transition(current, target)`（非法即抛 `IllegalTransitionError`，类在 `:46`）。
- 测试：`tests/test_state.py:89 test_illegal_edges_raise` 用 `pytest.raises` 参数化覆盖 **12 条非法边**（含 `cancelled → confirmed`）；`:68 test_full_matrix_36_combinations` 遍历 **6×6=36** 种组合逐条断言与常量表一致；`:58 test_constant_table_matches_requirement_text` 断言常量表与需求文字一致；`:114 test_terminal_states_have_no_outgoing` 断言三个终态无出边。
- 证据：`docs/evidence/pytest-sqlite-verbose.txt` 中 `test_state.py::test_illegal_edges_raise[...]` 共 12 条 PASSED。

### AC2：10 个并发请求抢 3 个容量，只成功 3 个

- 实现：`app/services/booking.py:164 reserve_capacity()` 用条件更新 `UPDATE visit_slot SET booked_count = booked_count + 1 WHERE id = :id AND deleted_at IS NULL AND status = 'open' AND booked_count < capacity RETURNING booked_count`；`:242 create_booking()` 刻意让这条 UPDATE 成为事务里的**第一条 SQL**，把并发竞争收敛到数据库一行上，不做「先读后写」。
- 测试：`tests/test_concurrency.py:56 test_ten_concurrent_requests_only_three_succeed`——`threading.Barrier(10)` + `ThreadPoolExecutor(max_workers=10)`，每个线程独立 Session/连接，断言成功 3、失败 7、`errors == []`、`booked_count == 3`、库中恰好 3 行且 `booking_no` 与成功集合一致；另有 `:146 test_reserve_capacity_is_atomic_at_sql_level`（直接压条件 UPDATE）、`:107 test_repeated_rounds_never_exceed_capacity`（3 轮各 6 线程抢 2 容量）、`:88 test_concurrent_booking_numbers_are_unique`（20 线程取号不重复）、`:136 test_sequential_fourth_booking_is_rejected`。
- 证据：`docs/evidence/pytest-sqlite-verbose.txt` 与 `pytest-postgres16-verbose.txt` 中 5 条并发用例 PASSED（SQLite 与真 PG 各跑一遍）。
- 并发语义差异见第 8 节。

### AC3：直接读数据库原始列，mobile 必须是密文

- 实现：`app/crypto/pii.py:135 encrypt()`（AES-256-GCM，`v1.<base64url(nonce|ct|tag)>`，AAD 绑定字段）、`:142 decrypt()`、`:157 blind_index()`（HMAC-SHA256 十六进制）；`app/services/booking.py` 建单时只把密文与盲索引写库。
- 测试：`tests/test_pii.py:29 test_raw_column_is_ciphertext`（`text('SELECT mobile FROM visit_booking')` 绕过 ORM，断言 ≠ 明文、以 `v1.` 开头、可解密还原）；`:49 test_no_plaintext_anywhere_in_raw_row`（整行原始值里搜不到明文）；`:63 test_mobile_hash_is_64_hex_digest`（`^[0-9a-f]{64}$` 且等于同密钥重算值）；`:96/:103/:111` 错误密钥、篡改密文、AAD 不匹配均解密失败；`tests/test_api.py` 端到端再验一次（响应只给 `138****0001`）。
- 证据：`docs/evidence/pytest-sqlite-verbose.txt` 中 `test_pii.py` 12 条 PASSED。

### 边界与约束

| 场景 | 测试 |
| --- | --- |
| 参观人数 0 / 6 / -1 / 99 拒绝，1 / 3 / 5 通过 | `tests/test_bounds.py::test_visitor_count_out_of_range_is_rejected` / `...within_range_is_accepted` |
| 备注 200 字通过、201 字拒绝（服务层 + DB CHECK） | `test_note_length_boundary`、`test_db_check_rejects_overlong_note` |
| 核销码必须 6 位数字（含 `000000`） | `test_verify_code_must_be_six_digits`、`test_verify_code_accepts_leading_zeros` |
| 预约号同日递增、跨日重置、单日上限 9999、格式解析 | `test_booking_no_format_and_increment`、`test_booking_no_resets_on_a_new_day`、`test_booking_no_exhaustion_is_rejected`、`test_booking_no_parse_rejects_bad_format` |
| 容量改小于已占用拒绝（服务层 + DB CHECK） | `test_capacity_cannot_shrink_below_booked`、`test_db_check_rejects_capacity_below_booked` |
| 同号同时段查重、取消后可重订 | `test_duplicate_mobile_in_same_slot_is_rejected`、`test_duplicate_allowed_again_after_cancel` |
| 关闭时段 / 过去日期 / 软删除时段 | `test_closed_slot_is_rejected`、`test_past_date_is_rejected`、`test_soft_deleted_slot_is_not_usable` |
| 非法 purpose / source（含绕过 ORM 的库层 CHECK） | `test_invalid_enum_values_are_rejected`、`test_db_check_rejects_invalid_enum` |
| 非法手机号 | `test_invalid_mobile_is_rejected` |
| 时段容量默认 3 组 | `test_slot_defaults_to_three_groups` |
| 迁移可升级/可回退、与模型无漂移、在 PG 实库执行 | `tests/test_migration.py` 共 19 项 |

## 7. 关键设计说明

1. **容量以「组」计**：`capacity` 是当天该时段可接待的组数（默认 3 组），`booked_count` 每组 +1，与 `visitor_count`（1–5 人）解耦。这样 10 个人分 10 单也只会占 3 个名额中的 3 个——这正是 AC2 的场景。
2. **防超卖只靠一条条件 UPDATE**：不先 `SELECT` 再 `UPDATE`，避免读写之间的竞态；`booked_count <= capacity` 的 CHECK 作为库层兜底，即使有人绕过服务层也无法把库写成超卖状态。
3. **预约号单条 SQL 取号**：`visit_booking_no_seq` 按参观日期一行，用方言 upsert（`ON CONFLICT ... DO UPDATE ... RETURNING`）原子自增，并发下不重号；单日 9999 上限。
4. **状态机是纯函数**：`transition()` 不碰数据库，接口层与服务层共用同一张常量表，便于单测 36 组合与未来按客户要求调整。
5. **枚举落 VARCHAR + CHECK**：`native_enum=False` + `create_constraint=True`，避免 PostgreSQL 原生枚举的 ALTER TYPE 锁与顺序依赖，同时保留库层校验。
6. **PII 分密钥**：根密钥经 HKDF 派生出加密键与盲索引键，互不复用；密文带版本前缀，便于将来轮换。

## 8. 并发语义：SQLite 与 PostgreSQL 的差异（重要）

| 维度 | PostgreSQL 16（生产） | SQLite（本地复现） |
| --- | --- | --- |
| 并发闸门 | 条件 UPDATE 在目标行上加行锁，天然串行化 | 整个库一把写锁（WAL 下读写可并发、写写互斥） |
| 冲突表现 | 后到事务等待行锁，拿到锁后 `booked_count < capacity` 已不成立 → 0 行 → `slot_full` | 后到事务可能直接拿到 `SQLITE_BUSY` |
| 本实现的处理 | 无需额外重试 | `app/db.py::run_with_retry()` 对写锁冲突做指数退避重试（8 次），重试后仍按条件 UPDATE 判定容量 |
| 结论 | 语义即生产语义 | 结论一致（不超卖），但锁粒度更粗、吞吐不同，故 README 明确告知差异 |

并发用例在两种数据库上都真实跑过：SQLite 上 10 线程抢 3 名额成功 3 个；PostgreSQL 16.16 上同样成功 3 个（`docs/evidence/pytest-postgres16.txt`）。

## 9. 已知限制

1. **鉴权与租户隔离未接**：接口从请求体显式接收 `org_id`/`site_id`，登录态、网关鉴权、越权校验由平台统一网关负责，本仓库只做数据层与业务规则。上线前须在网关侧补齐，并把 `org_id` 改为从令牌解析。
2. **Redis 未接入**：核销码有效期配置项 `BOOKING_VERIFY_TTL_MINUTES` 仅做配置预留，未实现「过期即失效」与限流（工单未要求）。生产建议用 Redis 存核销码 TTL 与预约幂等键。
3. **前端未包含**：本工单为数据层交付，未提供 React + TDesign 页面；接口契约见第 5 节与 `app/schemas.py`。
4. **「全空间」时段唯一性由应用层保证**：唯一索引 `uq_visit_slot_window` 对 `space_scope IS NULL` 不生效（SQL 中 NULL 互不相等），已用 `ensure_slot_window_free()` 在创建时去重并返回 409；若要库层强约束，需改用 `COALESCE(space_scope,'')` 表达式索引（PostgreSQL 支持，SQLite 需表达式索引，属后续优化）。
5. **rescheduled 的出边是推断**：需求只规定了 `pending`/`confirmed` 的出边，本实现把 `rescheduled` 视为非终态中转（只能到 `confirmed`/`cancelled`），已写入字段字典；若客户另有规定只需改常量表。
6. **软删除时段的连带处理未定义**：删除/下线时段不会自动取消其下已有预约，需求未规定，故未实现。
7. **SQLite 与 PG 的校验差异**：超长备注在 PG 上由 `varchar(200)` 先抛 `DataError`、在 SQLite 上由 CHECK 抛 `IntegrityError`，测试对两者都接受（结论一致：写不进库）。
8. **未提供导出/统计**：到访名单导出、时段利用率报表不在本工单范围。

## 10. 测试与证据清单

| 文件 | 用例数 | 覆盖 |
| --- | --- | --- |
| `tests/test_state.py` | 33 | 状态机 36 组合、12 条非法边、终态、自流转、服务层流转与取消释放容量、核销码 |
| `tests/test_concurrency.py` | 5 | AC2 10 线程抢 3 容量、并发取号、多轮压容量、SQL 级原子性 |
| `tests/test_pii.py` | 12 | AC3 原生 SQL 读密文、整行无明文、盲索引 64 hex、错钥/篡改/AAD、缺密钥即失败、源码无硬编码密钥 |
| `tests/test_bounds.py` | 37 | 人数/备注/核销码/预约号/容量/查重/枚举/手机号边界 + 库层 CHECK 兜底 |
| `tests/test_migration.py` | 19 | 升级建表、列集合对齐、无漂移、CHECK/索引存在、回退到 base、PG 实库升级+回退 |
| `tests/test_api.py` | 18 | 端到端：建时段/预约/流转/核销/容量调整/422 校验/重复窗口/AC3 密文 |
| 合计 | 124 | SQLite 123 passed + 1 skipped；PostgreSQL 16 124 passed |

证据文件（真实运行输出，未改写）：

- `docs/evidence/pytest-sqlite.txt` / `pytest-sqlite-verbose.txt`
- `docs/evidence/pytest-postgres16.txt` / `pytest-postgres16-verbose.txt`

## 11. 与其他工单的对接点

- **空间/会所主数据**：`site_id`、`space_scope`、`interest_space_slug` 期望由空间主数据工单提供字典值；本仓库用 UUID 与字符串占位，未做外键。
- **会员/客户主数据**：预约单不复制会员档案，仅存手机号盲索引；后续如需关联会员，加 `member_id` 可空列即可，无需改现有约束。
- **通知（短信/小程序订阅消息）**：核销码与管理令牌应由通知工单在创建后发送；本仓库仅在创建响应返回一次。
- **前台/官网/小程序**：三个渠道通过 `source` 区分，共用同一套建单接口。
