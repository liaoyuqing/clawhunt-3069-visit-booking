# 参观预约数据字典（S4-SITE-024）

本文件是工单要求的「字段字典」交付物：逐列说明两张业务表与一张辅助表的类型、可空、默认值、约束与业务含义，并给出预约号规则、状态机、PII 加密方案与索引/约束清单。

## 0. 通用约定

- 数据库：PostgreSQL 16（生产）；本地零依赖复现使用 SQLite 3.45（同一套模型与迁移）。
- 主键 `id` 为 UUID（应用层 `uuid4` 生成，不依赖数据库序列），便于多端（官网/小程序/前台）离线生成与合并。
- 业务表统一携带 `org_id`、`site_id`、`created_at`、`created_by`、`updated_at`、`deleted_at`（软删除）；所有查询默认追加 `deleted_at IS NULL`。
- 本模块不涉及金额；若后续加入押金/费用，按平台约定一律以「分」存整数，禁止浮点。
- 枚举一律落 `VARCHAR + CHECK`（`native_enum=False`），不使用 PostgreSQL 原生 ENUM：避免枚举变更时的表锁与顺序依赖，且 SQLite 与 PG 行为一致。
- 时间字段语义：`date`/`start_time`/`end_time` 为业务本地时间（示例会所所在时区），不存时区偏移；`created_at`/`updated_at`/`deleted_at` 为带时区时间戳（`timestamptz`）。
- 所有示例数据均为虚构（「示例会所」「示例科技（虚构）」「张三」「13800000001」）。

## 1. visit_slot（可约时段）

| 列名 | 类型 | 可空 | 默认值 | 说明与约束 |
| --- | --- | --- | --- | --- |
| id | UUID | 否 | uuid4 | 主键 |
| org_id | UUID | 否 | — | 租户标识 |
| site_id | UUID | 否 | — | 空间/门店标识；与 date、start_time、space_scope 组成唯一窗口 `uq_visit_slot_window` |
| date | DATE | 否 | — | 参观日期。ORM 属性名 `visit_date`（`date` 与 Python 内置名冲突），列名沿用需求原文的 `date` |
| start_time | TIME | 否 | — | 时段开始时间 |
| end_time | TIME | 否 | — | 时段结束时间；CHECK `end_time > start_time` |
| capacity | INTEGER | 否 | 3 | 可约组数。**1 组 = 1 张预约单**，不按参观人数折算；CHECK `capacity >= 1` |
| booked_count | INTEGER | 否 | 0 | 已占用组数；CHECK `booked_count >= 0` 且 `booked_count <= capacity`（库层兜底，防超卖） |
| space_scope | VARCHAR(64) | 是 | NULL | 参观范围 slug（如 `quiet-zone`）；NULL 或空串表示「全空间」 |
| status | VARCHAR(16) | 否 | 'open' | 枚举 `open`/`closed`。`closed` 时段不再接受新预约（已存在的预约不受影响） |
| created_at | TIMESTAMPTZ | 否 | now() | 创建时间 |
| created_by | UUID | 是 | NULL | 创建人；官网/小程序提交为空，前台代订填员工 id |
| updated_at | TIMESTAMPTZ | 否 | now() | 更新时间（ORM `onupdate`） |
| deleted_at | TIMESTAMPTZ | 是 | NULL | 软删除标记；非空即视为下线，不能再被预约 |

派生属性（不入库）：`remaining = max(capacity - booked_count, 0)`、`is_full`。

## 2. visit_booking（预约单）

| 列名 | 类型 | 可空 | 默认值 | 说明与约束 |
| --- | --- | --- | --- | --- |
| id | UUID | 否 | uuid4 | 主键 |
| org_id | UUID | 否 | — | 租户标识（查重与唯一约束按租户隔离） |
| site_id | UUID | 否 | — | 站点标识 |
| booking_no | VARCHAR(20) | 否 | — | 预约号，格式见第 4 节；唯一索引 `uq_visit_booking_no` |
| slot_id | UUID | 否 | — | 外键 `visit_slot.id`，`ON DELETE RESTRICT` |
| visitor_name | VARCHAR(64) | 否 | — | 参观人姓名 |
| mobile | VARCHAR(255) | 否 | — | **手机号密文**（AES-256-GCM），格式 `v1.<base64url(nonce\|ct\|tag)>`；ORM 属性名 `mobile_ciphertext`，列名沿用需求原文的 `mobile` |
| mobile_hash | VARCHAR(64) | 否 | — | 手机号盲索引：归一化后 HMAC-SHA256，**64 位小写十六进制**；用于查重与等值检索，不可反推 |
| company_name | VARCHAR(128) | 是 | NULL | 公司/机构名称 |
| visitor_count | INTEGER | 否 | 1 | 参观人数，1–5；CHECK `visitor_count BETWEEN 1 AND 5` |
| interest_space_slug | VARCHAR(64) | 是 | NULL | 意向空间 slug，用于销售线索分配 |
| purpose | VARCHAR(16) | 否 | 'office' | 参观目的：`office`/`event`/`membership`/`other` |
| note | VARCHAR(200) | 是 | NULL | 备注；CHECK `length(note) <= 200` |
| status | VARCHAR(16) | 否 | 'pending' | 预约状态，见第 5 节状态机 |
| verify_code | VARCHAR(6) | 否 | — | 6 位数字核销码（前导零保留）；CHECK `length(verify_code) = 6` |
| manage_token_hash | VARCHAR(64) | 否 | — | 预约管理令牌的 SHA-256（64 位十六进制）；令牌明文只在创建响应中返回一次 |
| source | VARCHAR(16) | 否 | 'site' | 来源渠道：`site`（官网）/`mini`（小程序）/`front_desk`（前台） |
| consent_version | VARCHAR(32) | 是 | 'v1.0' | 用户同意的隐私告知版本号，用于合规追溯 |
| cancelled_reason | VARCHAR(200) | 是 | NULL | 取消原因；CHECK `length(cancelled_reason) <= 200` |
| created_at | TIMESTAMPTZ | 否 | now() | 创建时间 |
| created_by | UUID | 是 | NULL | 创建人 |
| updated_at | TIMESTAMPTZ | 否 | now() | 更新时间 |
| deleted_at | TIMESTAMPTZ | 是 | NULL | 软删除标记 |

注：`verify_code` 为 6 位数字短期凭证，按核销场景需要可读比对，故存明文列但仅在创建响应与核销校验中使用；接口查询响应从不返回它。

## 3. visit_booking_no_seq（预约号日序号）

| 列名 | 类型 | 可空 | 默认值 | 说明与约束 |
| --- | --- | --- | --- | --- |
| seq_date | DATE | 否 | — | 主键，按日一行 |
| last_seq | INTEGER | 否 | 1 | 当日已发出的最大序号；CHECK `last_seq >= 1` |
| updated_at | TIMESTAMPTZ | 否 | now() | 最近一次取号时间 |

## 4. 预约号规则

- 格式：`VB` + `YYYYMMDD` + 4 位零填充日序号，共 14 位，例如 `VB202612030001`。
- 日序号按「参观日期」分组（不是下单日期），每天从 `0001` 开始。
- 取号在**单条 SQL** 内完成自增并返回新值：PostgreSQL 用 `INSERT ... ON CONFLICT (seq_date) DO UPDATE SET last_seq = last_seq + 1 RETURNING last_seq`，SQLite 用同语义 upsert；并发下不会出现重号。
- 单日上限 9999；用尽抛 `BookingNoExhaustedError`，接口层返回 409（`booking_no_exhausted`）。
- 解析函数 `parse_booking_no()` 会校验前缀、长度与日期合法性，非法则抛 `BookingNoError`。

## 5. 预约状态机（6 状态）

允许边（`app/domain/booking_state.py` 的 `ALLOWED_TRANSITIONS` 常量表，共 8 条）：

| 当前状态 | 允许流转到 | 业务含义 |
| --- | --- | --- |
| pending | confirmed | 运营确认预约 |
| pending | cancelled | 用户/运营取消 |
| confirmed | checked_in | 到场核销（必须带正确核销码） |
| confirmed | no_show | 到访时间已过仍未到 |
| confirmed | cancelled | 到访前取消 |
| confirmed | rescheduled | 改约（保留原单，另建新时段单） |
| rescheduled | confirmed | 改约完成，新时段已确认 |
| rescheduled | cancelled | 改约后取消 |

终态（`TERMINAL_STATUSES`）：`cancelled`、`checked_in`、`no_show`。任何从终态出发的流转（包括转回自身）都抛 `IllegalTransitionError`。

说明：需求原文只给出了 `pending` 与 `confirmed` 的出边，未定义 `rescheduled` 的出边。本实现按「`rescheduled` 是非终态的中转状态」处理，只允许 `confirmed`（改约完成）与 `cancelled`（改约后取消）。**若客户方另有规定，只需改这一张常量表**，`transition()` 与全部接口/测试都以该表为唯一事实来源（测试用 6×6=36 组合逐条比对）。

补充规则：

- `pending → confirmed` 不需要核销码；`→ checked_in` 必须带正确核销码（`hmac.compare_digest` 常量时间比对），错误返回 400 `verify_code_mismatch`，缺失返回 422。
- `→ cancelled` 会同时释放时段容量（`booked_count - 1`）并写入 `cancelled_reason`（可选）。
- 所有流转由纯函数 `transition(current, target)` 判定合法性，服务层再做持久化，因此状态机可脱离数据库单测。

## 6. 个人信息的加密与检索

| 项 | 方案 |
| --- | --- |
| 根密钥 | 环境变量 `SITE_PII_KEY`，接受 32 字节随机密钥的 urlsafe base64 或 64 位十六进制；**代码与仓库中没有任何密钥字面量，缺失即启动失败** |
| 子密钥派生 | HKDF-SHA256（`salt=b"site-visit/pii/v1"`），分别派生 `aes-256-gcm` 加密键与 `hmac-sha256` 盲索引键，互不复用 |
| 加密算法 | AES-256-GCM，12 字节随机 nonce，AAD 固定为 `b"visit_booking.mobile:v1"`（绑定字段语义，防跨字段重放）；密文格式 `v1.<base64url(nonce\|ciphertext\|tag)>` |
| 查重/检索 | `mobile_hash` = HMAC-SHA256(归一化手机号) 的十六进制；同号同值可判等，但无法从哈希反推号码 |
| 归一化 | 去除空格、连字符、括号与 `+86` 前缀，校验 `^1[3-9][0-9]{9}$`（大陆手机号），非法抛 `MobileFormatError` |
| 展示 | 接口一律返回脱敏值 `138****0001`，永不返回明文或密文 |
| 管理令牌 | 32 字节随机量，仅在创建响应返回一次；库内只存 SHA-256 |
| 轮换 | 密文带 `v1` 版本前缀，后续轮换密钥时可新增 `v2` 并双读，属预留设计 |

## 7. 索引与唯一约束

| 名称 | 表 | 列 | 唯一 | 说明 |
| --- | --- | --- | --- | --- |
| uq_visit_slot_window | visit_slot | site_id, date, start_time, space_scope | 是 | 同一站点同一窗口只允许一个时段；`space_scope IS NULL` 在 SQL 中互不相等，故「全空间」去重由服务层 `ensure_slot_window_free()` 补齐 |
| ix_visit_slot_site_date | visit_slot | site_id, date | 否 | 官网按日查询可约时段 |
| uq_visit_booking_no | visit_booking | booking_no | 是 | 预约号全局唯一 |
| ix_visit_booking_mobile_hash | visit_booking | org_id, mobile_hash | 否 | 按手机号回溯该客户的历史预约 |
| uq_visit_booking_active_mobile | visit_booking | org_id, mobile_hash, slot_id（部分索引） | 是 | 同一租户、同一手机号、同一时段只允许一张「有效」预约；`WHERE status IN ('pending','confirmed','rescheduled','checked_in')`，取消后可重订 |
| ix_visit_booking_slot_status | visit_booking | slot_id, status | 否 | 时段维度的到访名单与容量核对 |
| ix_visit_booking_manage_token | visit_booking | manage_token_hash | 否 | 用户凭管理令牌查询/改约 |

## 8. 数据库层 CHECK 约束清单

| 约束名 | 表 | 表达式 | 目的 |
| --- | --- | --- | --- |
| visit_slot_capacity_min | visit_slot | capacity >= 1 | 容量不能为 0 或负数 |
| visit_slot_booked_min | visit_slot | booked_count >= 0 | 计数不能为负 |
| visit_slot_booked_within_capacity | visit_slot | booked_count <= capacity | **防超卖的库层兜底** |
| visit_slot_time_order | visit_slot | end_time > start_time | 时间窗合法 |
| visit_booking_visitor_count_range | visit_booking | visitor_count BETWEEN 1 AND 5 | 人数 1–5 |
| visit_booking_note_len | visit_booking | length(note) <= 200 | 备注长度 |
| visit_booking_cancel_reason_len | visit_booking | length(cancelled_reason) <= 200 | 取消原因长度 |
| visit_booking_verify_code_len | visit_booking | length(verify_code) = 6 | 核销码位数 |
| visit_booking_no_seq_min | visit_booking_no_seq | last_seq >= 1 | 序号从 1 起 |

枚举字段另有由 `sa.Enum(native_enum=False, create_constraint=True)` 生成的 CHECK（`visit_slot_status`、`visit_booking_purpose`、`visit_booking_status`、`visit_booking_source`）。

## 9. 演进与迁移

- 表结构由 Alembic 管理：`alembic/versions/0001_visit_booking.py`（revision `0001_visit_booking`）建三张表、全部 CHECK 与索引，`downgrade` 可干净回退到 `base`。
- 迁移与模型的一致性由 `tests/test_migration.py` 保证：升级后逐表比对列集合，并用 Alembic `compare_metadata` 断言不存在建表/加列级漂移；在 PostgreSQL 上另有一条实库升级+回退用例。
- 新增字段遵循「先加可空列 → 回填 → 再加约束」三步，避免长事务锁表。
