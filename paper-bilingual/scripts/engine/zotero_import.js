/* Trusted Zotero Run JavaScript template. No PDF text is executed as code.
 * Native Zotero APIs own all database/file writes; no direct SQLite edits.
 */
const guard = __GUARD_PATH__;
const planPath = __PLAN_PATH__;
const expected = __PLAN_HASH__;
await IOUtils.makeDirectory(guard, {ignoreExisting: false});
try {
const bytes = await IOUtils.read(planPath);
const actual = Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)))
    .map(x => x.toString(16).padStart(2, "0")).join("");
if (actual !== expected) throw new Error("导入计划已更新，请重新打开最新脚本。");
const plan = JSON.parse(new TextDecoder().decode(bytes));
if (plan.server_id && Zotero.Server.LocalAPI.getServerID() !== plan.server_id) {
    throw new Error("Zotero 数据库已变化，停止写入。");
}
const libraryID = Zotero.Libraries.userLibraryID;
const receipt = {server_id:plan.server_id, plan_sha256:expected, batch_id: plan.batch_id, root_collection: plan.root_collection, items: []};
const all = await Zotero.Items.getAll(libraryID, true, false);
const canon = text => (text || "").normalize("NFKC").toLowerCase().replace(/[^\p{L}\p{N}]/gu, "");
const doiKey = text => (text || "").trim().replace(/^https?:\/\/(?:dx\.)?doi\.org\//i, "").toLowerCase();
const hash = async path => Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", await IOUtils.read(path))))
    .map(x => x.toString(16).padStart(2, "0")).join("");
const hasTag = (item, tag) => item.getTags().some(x => x.tag === tag);
async function collectionPath(names) {
    let parent = false, result;
    for (const name of names) {
        let matches = Zotero.Collections.getByLibrary(libraryID, true)
            .filter(c => c.name === name && (c.parentID || false) === parent);
        if (matches.length > 1) throw new Error("存在重复分类，无法唯一选择：" + name);
        result = matches[0];
        if (!result) {
            result = new Zotero.Collection();
            result.libraryID = libraryID;
            result.name = name;
            if (parent) result.parentID = parent;
            await result.saveTx();
        }
        parent = result.id;
    }
    return result;
}
for (const entry of plan.items) {
    const row = {source_sha256: entry.source_sha256, attachments: []};
    try {
        // Check both sources before making any library changes.
        for (const file of entry.files) {
            if (await hash(file.path) !== file.sha256) throw new Error("导入源文件校验失败：" + file.kind);
        }
        const tag = "paper-bilingual:source:" + entry.source_sha256;
        const matches = all.filter(i => !i.deleted && i.isRegularItem() && (
            hasTag(i, tag) ||
            (entry.doi && doiKey(i.getField("DOI")) === doiKey(entry.doi)) ||
            canon(i.getField("title")) === canon(entry.title_en)
        ));
        if (matches.length > 1) throw new Error("多个条目匹配，不能自动决定父条目。");
        let item = matches[0];
        if (item) {
            const doi = doiKey(item.getField("DOI"));
            if (entry.doi && doi && doi !== doiKey(entry.doi)) throw new Error("父条目 DOI 冲突");
            if (canon(item.getField("title")) !== canon(entry.title_en) &&
                !(entry.doi && doi === doiKey(entry.doi))) throw new Error("父条目题名冲突");
        }
        if (!item) {
            // Missing bibliographic fields stay empty; do not fabricate authors/year/type.
            item = new Zotero.Item("document");
            item.libraryID = libraryID;
            item.setField("title", entry.title_en);
            item.setField("shortTitle", entry.title_zh);
            item.addTag(tag);
            await item.saveTx();
            all.push(item);
        }
        const collection = await collectionPath([plan.root_collection, ...entry.collection_path]);
        item.addToCollection(collection.id);
        item.addTag(tag);
        await item.saveTx();
        row.parent_key = item.key;
        row.collection_key = collection.key;
        for (const file of entry.files) {
            const attachmentTag = "paper-bilingual:" + file.kind + ":" + file.sha256;
            const children = await Zotero.Items.getAsync(item.getAttachments());
            let attachment;
            for (const child of children) {
                if (child.attachmentLinkMode !== Zotero.Attachments.LINK_MODE_IMPORTED_FILE) continue;
                const path = await child.getFilePathAsync();
                if (path && await hash(path) === file.sha256
                    && (file.kind !== "bilingual" || path.split(/[\\/]/).pop() === entry.filename)) {
                    attachment = child;
                    break;
                }
            }
            if (!attachment) {
                attachment = await Zotero.Attachments.importFromFile({
                    file: file.path, parentItemID: item.id, title: file.kind === "original" ? "原文" : entry.title_zh,
                    contentType: "application/pdf"
                });
            }
            attachment.addTag(attachmentTag);
            if (file.kind === "bilingual") attachment.addTag("paper-bilingual:pair:" + entry.source_sha256 + ":" + file.sha256);
            await attachment.saveTx();
            const storedPath = await attachment.getFilePathAsync();
            if (!storedPath || await hash(storedPath) !== file.sha256) throw new Error("Zotero 保存后的文件校验失败。");
            row.attachments.push({kind: file.kind, key: attachment.key, path: storedPath, sha256: file.sha256});
        }
        row.status = "imported";
    } catch (error) {
        row.status = "failed";
        row.message = String(error);
    }
    receipt.items.push(row);
    // A receipt after every paper makes interrupted imports resumable and idempotent.
    await Zotero.File.putContentsAsync(plan.receipt_path, JSON.stringify(receipt, null, 2));
}
await Zotero.File.putContentsAsync(plan.receipt_path, JSON.stringify(receipt, null, 2));
return JSON.stringify({batch_id: plan.batch_id, imported: receipt.items.filter(x => x.status === "imported").length,
    failed: receipt.items.filter(x => x.status !== "imported").length, receipt: plan.receipt_path});

} finally {
    await IOUtils.remove(guard);
}
