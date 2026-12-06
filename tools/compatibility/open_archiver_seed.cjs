// Fixed owned-sandbox seeder. All fixture data/keys arrive on stdin, never argv.
// Uses release CryptoService/StorageService; bypasses import/indexing/extraction.
const fs = require('node:fs');
const crypto = require('node:crypto');
const {Client} = require('/app/packages/backend/node_modules/pg');
const {CryptoService} = require('/app/packages/backend/dist/services/CryptoService.js');
const {StorageService} = require('/app/packages/backend/dist/services/StorageService.js');

async function main() {
  const payload = JSON.parse(fs.readFileSync(0, 'utf8'));
  const {value, credentials, readers} = payload;
  const client = new Client({connectionString: process.env.DATABASE_URL});
  await client.connect();
  await client.query('BEGIN');
  const counts = await client.query('SELECT (SELECT COUNT(*) FROM ingestion_sources)::int AS sources, (SELECT COUNT(*) FROM archived_emails)::int AS messages, (SELECT COUNT(*) FROM api_keys)::int AS keys');
  if (Object.values(counts.rows[0]).some(n => n !== 0)) throw Error('fixture_target_not_empty');
  for (const reader of readers) {
    const policy = [{action: 'read', subject: 'ingestion', conditions: {id: reader.source}},
                    {action: ['read','search'], subject: 'archive', conditions: {ingestionSourceId: reader.source}}];
    await client.query('INSERT INTO users(id,email,first_name,last_name) VALUES($1,$2,$3,$4)', [reader.id, reader.name+'@fixtures.example', 'Fixture', 'Reader']);
    await client.query('INSERT INTO roles(id,name,slug,policies) VALUES($1,$2,$2,$3)', [reader.id, reader.name, JSON.stringify(policy)]);
    await client.query('INSERT INTO user_roles(user_id,role_id) VALUES($1,$1)', [reader.id]);
  }
  for (const source of value.sources) {
    const reader = readers.find(r => r.source === source.id);
    await client.query("INSERT INTO ingestion_sources(id,user_id,name,provider,status,preserve_original_file,credentials) VALUES($1,$2,$3,'eml_import','imported',FALSE,$4)", [source.id,reader.id,source.name,CryptoService.encryptObject({})]);
  }
  for (const m of value.messages) {
    await client.query('INSERT INTO archived_emails(id,ingestion_source_id,user_email,message_id_header,sent_at,subject,sender_name,sender_email,recipients,storage_path,storage_hash_sha256,size_bytes,is_indexed,has_attachments,path) VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,TRUE,$13,$14)',
      [m.id,m.source,m.user_email,m.message_id,m.sent,m.subject,m.sender_name,m.sender_email,JSON.stringify(m.recipients),m.storage_path,m.hash,m.size,m.has_attachments,m.folder]);
  }
  for (const a of value.attachments) {
    await client.query('INSERT INTO attachments(id,filename,mime_type,size_bytes,content_hash_sha256,storage_path,ingestion_source_id) VALUES($1,$2,$3,$4,$5,$6,$7)', [a.id,a.file_name,a.content_type,a.size,a.hash,a.path,a.source]);
    await client.query('INSERT INTO email_attachments(email_id,attachment_id) VALUES($1,$2)',[a.message,a.id]);
  }
  for (const [role, token] of Object.entries(credentials)) {
    const owner = readers[role === 'other' ? 1 : 0].id;
    await client.query("INSERT INTO api_keys(name,user_id,key,key_hash,expires_at) VALUES($1,$2,$3,$4,NOW()+INTERVAL '1 hour')", ['fixture-'+role,owner,CryptoService.encrypt(token),crypto.createHash('sha256').update(token).digest('hex')]);
  }
  const storage = new StorageService();
  for (const f of value.files) {
    if (!/^fixture\/(messages|attachments)\/[a-f0-9-]{36}\.(eml|bin)$/.test(f.path)) throw Error('fixture_path_refused');
    await storage.put(f.path,Buffer.from(f.content,'base64'),{overwrite:false});
  }
  // Search documents are explicit fixtures. No attachment extraction is performed.
  async function request(path, method='GET', body) {
    const result = await fetch('http://127.0.0.1:7700'+path,{method,headers:{Authorization:'Bearer '+process.env.MEILI_MASTER_KEY,'Content-Type':'application/json'},body:body === undefined ? undefined : JSON.stringify(body),signal:AbortSignal.timeout(10000),redirect:'error'});
    if (!result.ok) throw Error('fixture_search_failed');
    return result.json();
  }
  async function task(value) {
    if (!Number.isInteger(value.taskUid)) throw Error('fixture_task_refused');
    for (let i=0;i<100;i++) {
      const status = await request('/tasks/'+value.taskUid);
      if (status.status==='succeeded') return;
      if (status.status==='failed'||status.status==='canceled') throw Error('fixture_task_failed');
      await new Promise(resolve=>setTimeout(resolve,100));
    }
    throw Error('fixture_task_timeout');
  }
  // Observe upstream's own startup settings; do not substitute fixture settings.
  let ready = false;
  for (let i=0;i<100;i++) {
    const settings = await request('/indexes/emails/settings');
    if (['ingestionSourceId','userEmail','timestamp','hasAttachments'].every(n=>settings.filterableAttributes.includes(n)) && settings.sortableAttributes.includes('timestamp')) { ready=true; break; }
    await new Promise(resolve=>setTimeout(resolve,100));
  }
  if (!ready) throw Error('fixture_settings_not_ready');
  await task(await request('/indexes/emails/documents?primaryKey=id','POST',value.documents));
  const stats = await request('/indexes/emails/stats');
  if (stats.numberOfDocuments !== 60 || stats.isIndexing) throw Error('fixture_index_not_ready');
  await client.query('COMMIT');
  const actual = await client.query("SELECT (SELECT COUNT(*) FROM ingestion_sources)::int AS sources, (SELECT COUNT(*) FROM archived_emails)::int AS messages, (SELECT COUNT(*) FROM attachments)::int AS attachments, (SELECT COUNT(*) FROM users WHERE email LIKE 'fixture-reader-%@fixtures.example')::int AS readers, (SELECT COUNT(*) FROM api_keys)::int AS keys");
  await client.end();
  process.stdout.write(JSON.stringify({...actual.rows[0],files:value.files.length,documents:stats.numberOfDocuments}));
}
main().then(()=>process.exit(0),()=>process.exit(1));
