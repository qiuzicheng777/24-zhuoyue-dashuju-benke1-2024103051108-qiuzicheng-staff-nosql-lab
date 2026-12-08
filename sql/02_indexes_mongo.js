// Install indexes in an explicitly selected database. Existing TTL is not dropped.
const target = db.getName();
if (['admin', 'local', 'config', 'test'].includes(target)) {
  throw new Error('Select an explicit application database in the connection URI.');
}
db.employees.createIndex({dept_id:1,deleted:1});
db.employees.createIndex({name:1});
db.employees.createIndex({hire_date:1});
db.employees.createIndex({status:1,deleted:1});
db.employees.createIndex({dept_id:1,deleted:1,_id:1,hire_date:1},{name:'list_dept_deleted_emp_date'});
db.dept_stats.createIndex({count:-1,_id:1},{name:'report_order'});
db.operation_logs.createIndex({created_at:1},{name:'ttl_created_at',expireAfterSeconds:2592000});
db.emp_no_counter.updateOne({_id:'emp_no'},{$setOnInsert:{current_max:0}},{upsert:true});
