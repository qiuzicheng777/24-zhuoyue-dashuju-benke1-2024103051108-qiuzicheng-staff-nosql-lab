// =====================================================================
// 项目二 员工信息管理系统 - MongoDB 派生库集合与索引
// 数据库：staff_lab
// 四个集合：employees（员工宽表）/ dept_stats（部门统计）/
//           operation_logs（操作日志）/ emp_no_counter（工号计数器，仅对比实验）
// 幂等：createIndex 可重复执行；TTL 索引若已存在需先删除再重建
// 运行：mongosh "mongodb://127.0.0.1:27017/staff_lab" sql/02_indexes_mongo.js
// =====================================================================

const db = db.getSiblingDB('staff_lab');
const colls = db.getCollectionNames();

function ensureIndex(coll, keys, options) {
  db[coll].createIndex(keys, options || {});
}

// ---------- 1. 员工宽表 ----------
// _id 即工号，天然唯一，幂等 upsert 用 replace_one({_id: emp_no})
ensureIndex('employees', { dept_id: 1, deleted: 1 });      // 部门 + 删除标记 复合（列表筛选）
ensureIndex('employees', { name: 1 });                       // 姓名 普通索引
ensureIndex('employees', { hire_date: 1 });                  // 入职时间 范围筛选
ensureIndex('employees', { status: 1, deleted: 1 });         // 在职/删除 标记（统计与列表）

// ---------- 2. 部门统计（物化报表，秒开） ----------
ensureIndex('dept_stats', { count: -1 });                    // 按人数降序

// ---------- 3. 操作日志（TTL 自动过期） ----------
const ttlName = 'ttl_created_at';
if (colls.includes('operation_logs')) {
  db.operation_logs.getIndexes().forEach(idx => {
    if (idx.name === ttlName) db.operation_logs.dropIndex(ttlName);
  });
}
ensureIndex('operation_logs', { created_at: 1 }, {
  name: ttlName,
  expireAfterSeconds: NumberInt(30 * 24 * 3600)  // 30 天，演示审计追溯后自动清理
});

// ---------- 4. 工号计数器（仅用于与权威库序列的方案对比实验，不作生产来源） ----------
db.emp_no_counter.updateOne(
  { _id: 'emp_no' },
  { $setOnInsert: { current_max: NumberLong(0) } },
  { upsert: true }
);

print('MongoDB indexes ready on db:', db.getName());
db.getCollectionNames().forEach(c => print(' -', c));
