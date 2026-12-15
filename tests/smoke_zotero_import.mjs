// Exercise the real import template entirely in memory. No connection to Zotero.
import assert from 'node:assert/strict'
import {webcrypto, createHash} from 'node:crypto'
import {readFile} from 'node:fs/promises'

const template = await readFile(new URL('../paper-bilingual/scripts/engine/zotero_import.js', import.meta.url), 'utf8')
const sha = text => createHash('sha256').update(text).digest('hex')
const original = sha('original.pdf')
const files = ['original.pdf','测试文献.pdf'].map((path,i) => ({kind:i?'bilingual':'original',path,sha256:sha(path)}))
const entry = {source_sha256:original, title_en:'A Synthetic Study',title_zh:'测试文献',doi:'10.1111/test',
    collection_path:['实验'],filename:'测试文献.pdf',files}
const plan = JSON.stringify({root_collection:'自动分类文献',batch_id:'mock',items:[entry],receipt_path:'receipt'})
const script = template.replace('__GUARD_PATH__','"guard"').replace('__PLAN_PATH__','"plan"').replace('__PLAN_HASH__',JSON.stringify(sha(plan)))
const run = new (Object.getPrototypeOf(async function(){}).constructor)('Zotero','IOUtils','crypto',script)
let held=false, receipt, writes=0, mutated=false
const IOUtils={
    async makeDirectory(name,opts){assert.equal(name,'guard');assert.equal(opts.ignoreExisting,false);assert(!held);held=true},
    async remove(name){assert.equal(name,'guard');held=false},
    async read(path){return Buffer.from(path==='plan'?plan+(mutated?' ':''):path)}
}
const children=[], collections=[], items=[]
class Item {
    constructor(){this.fields={};this.tags=[];this.key='P';this.id=1}
    isRegularItem(){return true}
    setField(k,v){this.fields[k]=v}
    getField(k){return this.fields[k]}
    addTag(tag){this.tags.push({tag})}
    getTags(){return this.tags}
    addToCollection(id){this.collection=id}
    getAttachments(){return children}
    async saveTx(){writes++}
}
const Zotero={
    Libraries:{userLibraryID:1},Item,
    Items:{getAll:async()=>items,getAsync:async a=>a},
    File:{putContentsAsync:async (path,contents)=>{assert.equal(path,'receipt');receipt=JSON.parse(contents)}},
    Collection:class {async saveTx(){this.id=collections.push(this);this.key='C'+this.id}},
    Collections:{getByLibrary:()=>collections},
    Attachments:{LINK_MODE_IMPORTED_FILE:1,async importFromFile({file}){
        const a=new Item();a.key='A'+children.length;a.attachmentLinkMode=1;a.getFilePathAsync=async()=>file
        children.push(a);return a
    }}
}
mutated=true
await assert.rejects(run(Zotero,IOUtils,webcrypto),/计划已更新/)
assert(!held)
mutated=false
const first=new Item(),second=new Item()
first.setField('title',entry.title_en)
second.setField('DOI',entry.doi)
items.push(first,second)
await run(Zotero,IOUtils,webcrypto)
assert.equal(receipt.items[0].status,'failed')
assert.equal(writes,0)
assert.equal(collections.length,0)
items.length=0
for (let i=0;i<2;i++){
    const result=JSON.parse(await run(Zotero,IOUtils,webcrypto))
    assert.equal(result.imported,1,JSON.stringify(receipt))
    assert.equal(receipt.plan_sha256,sha(plan))
    assert.equal(receipt.items[0].attachments.length,2)
    assert.equal(children.length,2)
    assert.equal(collections.length,2)
    assert(!held)
}
assert(children[1].getTags().some(t=>t.tag==='paper-bilingual:pair:'+original+':'+files[1].sha256))
console.log('PASS 4 scenarios: stale plan, conflicting identities, managed import, retry without duplicate attachments')
