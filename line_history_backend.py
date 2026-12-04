"""Read stored LINE messages without opening a LINE chat or updating read state.

The private SQLite ABI is explicitly pinned to the analyzed executable. No key
material is read, no functions for marking chats read are called, and all SQL is
fixed SELECT statements. All calls belong to one backend worker thread.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import frida

from line_history_lifecycle import TargetLease, process_image_path, reject_existing_agent

FRIDA_VERSION = '17.30.1'

SUPPORTED_SHA256 = "ce2f4b88857db34bfe4c5d9628daa814a42a75cf41540330d21b6ae5e5548447"

CHAT_LIST_SQL = """
SELECT c._id AS id,
 COALESCE(NULLIF(p._displayNameOverridden,''),NULLIF(p._displayName,''),
          NULLIF(g._chatName,''),NULLIF(sc._name,''),
          NULLIF(parent._name,'') || ' · 스레드',c._id) AS name,
 c._unreadCount AS unread, c._lastUpdatedTime AS updated, c._lastMessage AS lastMessage,
 (SELECT m._text FROM _message m WHERE m._chatId=c._id
  ORDER BY m._createdTime DESC, m._id DESC LIMIT 1) AS latestText
FROM _chat c
LEFT JOIN _contact p ON p._mid=c._id
LEFT JOIN _groupChat g ON g._chatMid=c._id
LEFT JOIN _squareChat sc ON sc._squareChatMid=c._id
LEFT JOIN _squareThread thread ON thread._threadMid=c._id
LEFT JOIN _squareChat parent ON parent._squareChatMid=thread._chatMid
WHERE EXISTS(SELECT 1 FROM _message m WHERE m._chatId=c._id)
ORDER BY c._lastUpdatedTime DESC, c._id LIMIT 500 OFFSET
"""

DISCOVERY_JS = r"""
async function scanConnectionPointers(ranges, pattern, scanMemory=Memory.scan) {
 const addresses=[];
 const seen=new Set();
 const chunk=8*1024*1024;
 let rangeIndex=0,offset=0;
 function next() {
  while(rangeIndex<ranges.length) {
   const range=ranges[rangeIndex];
   if(offset>=range.size) {rangeIndex++;offset=0;continue;}
   const start=offset;offset+=chunk;
   return {base:range.base.add(start),size:Math.min(chunk+Process.pointerSize-1,range.size-start)};
  }
  return null;
 }
 function scan(base,size) {
  return new Promise((resolve,reject)=>{
   let failed=false;
   try {
    scanMemory(base,size,pattern,{
     onMatch(address) {
      const key=address.toString();
      if(!seen.has(key)) {seen.add(key);addresses.push(address);}
     },
     onError() {failed=true;},
     onComplete() {resolve(!failed);}
    });
   } catch(e) {reject(e);}
  });
 }
 async function worker() {
  let task;
  while((task=next())!==null) {
   if(await scan(task.base,task.size)) continue;
   // Heap pages may disappear mid-scan. Retry only the failed chunk in
   // smaller overlapping pieces; one stale page must not hide other handles.
   const retry=1048576;
   for(let off=0;off<task.size;off+=retry)
    await scan(task.base.add(off),Math.min(retry+Process.pointerSize-1,task.size-off));
  }
 }
 const workers=await Promise.allSettled(Array.from({length:4},worker));
 const failure=workers.find(result=>result.status==='rejected');
 if(failure) throw failure.reason;
 return addresses;
}
"""


AGENT = r"""
const image=Process.getModuleByName('LINE.exe');
const execAddress=image.base.add(0x188dbd0);
// Fail closed if the live function isn't the one analyzed for this build.
const signature=[0x4c,0x89,0x4c,0x24,0x20,0x4c,0x89,0x44,0x24,0x18];
for(let i=0;i<signature.length;i++) {
 if(execAddress.add(i).readU8()!==signature[i]) throw Error('SQLite 함수 코드가 검증된 버전과 다릅니다.');
}
const execute=new NativeFunction(execAddress,'int',['pointer','pointer','pointer','pointer','pointer']);
const freeError=new NativeFunction(image.base.add(0x1879ee0),'void',['pointer']);
let connection=null;
__DISCOVERY_JS__
function literal(value) {
 if(typeof value!=='string' || value.length>256 || value.indexOf('\x00')>=0) throw Error('잘못된 조회 식별자');
 return "'"+value.replace(/'/g,"''")+"'";
}
function query(db,sql,limit=2000) {
 if(db.add(0x60).readU32()!==0xa029a697) throw Error('LINE 데이터베이스 연결이 종료되었습니다.');
 const rows=[];
 let callbackError=null;
 const callback=new NativeCallback((_,n,values,names)=>{
  try {
   if(rows.length>=limit) {callbackError='조회 결과가 안전 한도를 초과했습니다.';return 1;}
   const row={};
   for(let i=0;i<n;i++) {
    const key=names.add(i*Process.pointerSize).readPointer().readUtf8String();
    const value=values.add(i*Process.pointerSize).readPointer();
    row[key]=value.isNull()?null:value.readUtf8String();
   }
   rows.push(row);return 0;
  } catch(e) {callbackError=e.message;return 1;}
 },'int',['pointer','int','pointer','pointer']);
 const error=Memory.alloc(Process.pointerSize);error.writePointer(ptr(0));
 const rc=execute(db,Memory.allocUtf8String(sql),callback,ptr(0),error);
 const p=error.readPointer();let message=null;
 if(!p.isNull()) {message=p.readUtf8String();freeError(p);}
 if(callbackError) throw Error(callbackError);
 if(rc!==0) throw Error('SQLite '+rc+': '+message);
 return rows;
}
function db() {if(connection===null)throw Error('LINE 연결이 필요합니다.');return connection;}
function state(id) {
 return query(db(),"SELECT _unreadCount, _sendChatCheckedId, _firstUnreadId FROM _chat WHERE _id="+literal(id));
}
rpc.exports={
 async connect() {
  const pattern=image.base.add(0x38e26a0).toMatchPattern();
  const candidates=[];
  const ranges=Process.enumerateRanges({protection:'rw-',coalesce:true}).filter(r=>!r.file);
  const addresses=await scanConnectionPointers(ranges,pattern);
  // Only reads are parallel. Validate each handle and execute SQL serially.
  for(const p of addresses) {
   try {
    if(p.add(0x60).readU32()!==0xa029a697) continue;
    const tables=query(p,"SELECT name FROM sqlite_master WHERE type='table' AND name IN ('_chat','_contact','_message')");
    if(tables.length!==3) continue;
    const info=query(p,'SELECT MAX(_lastUpdatedTime) AS latest, COUNT(*) AS chats FROM _chat')[0];
    candidates.push({p,latest:Number(info.latest||0),chats:Number(info.chats||0)});
   } catch(e) { /* Other open SQLite handles aren't necessarily the chat DB. */ }
  }
  candidates.sort((a,b)=>b.latest-a.latest || b.chats-a.chats);
  if(!candidates.length) throw Error('로그인된 LINE 대화 데이터베이스를 찾지 못했습니다.');
  connection=candidates[0].p;
  return {chats:candidates[0].chats};
 },
 chats(offset) {
  if(!Number.isSafeInteger(offset) || offset<0) throw Error('잘못된 대화 목록 커서');
  return query(db(),`__CHAT_LIST_SQL__ `+offset);
 },
 readerNames(ids) {
  if(!Array.isArray(ids) || ids.length>500) throw Error('잘못된 읽음 사용자 목록');
  if(!ids.length) return [];
  return query(db(),`SELECT _mid AS id,
   COALESCE(NULLIF(_displayNameOverridden,''),NULLIF(_displayName,'')) AS name
   FROM _contact WHERE _mid IN (`+ids.map(literal).join(',')+')');
 },
 history(id,beforeTime,beforeId) {
  const unreadBefore=state(id);
  const key=literal(id);
  const total=query(db(),'SELECT COUNT(*) AS count FROM _message WHERE _chatId='+key)[0].count;
  const receipt=query(db(),'SELECT _memberHistory AS history FROM _chat WHERE _id='+key);
  let older='';
  if(beforeTime!==null && beforeTime!==undefined) {
   if(!Number.isSafeInteger(beforeTime) || beforeTime<0) throw Error('잘못된 시간 커서');
   older=' AND (m._createdTime<'+beforeTime+' OR (m._createdTime='+beforeTime+' AND m._id<'+literal(beforeId)+'))';
  }
  const rows=query(db(),`SELECT m._id AS id, m._createdTime AS time, m._from AS sender, m._to AS recipient,
   m._text AS text, m._contentType AS contentType, m._contentMetadata AS metadata, m._status AS status,
   COALESCE(NULLIF(p._displayNameOverridden,''),p._displayName,m._from) AS senderName,
   CASE WHEN m._from IN (SELECT _mid FROM _profile) THEN 1 ELSE 0 END AS mine
   FROM _message m LEFT JOIN _contact p ON p._mid=m._from WHERE m._chatId=`+key+older+' ORDER BY m._createdTime DESC, m._id DESC LIMIT 100');
  const unreadAfter=state(id);
  if(JSON.stringify(unreadBefore)!==JSON.stringify(unreadAfter))
   throw Error('조회 도중 LINE의 읽음 상태가 바뀌었습니다. 다른 기기나 LINE 창의 동작을 확인하세요.');
  return {rows:rows.reverse(),total:Number(total),unread:unreadAfter.length?Number(unreadAfter[0]._unreadCount||0):0,
   stateUnchanged:true,receiptHistory:receipt.length?receipt[0].history:null};
 }
};
""".replace('__CHAT_LIST_SQL__', CHAT_LIST_SQL).replace('__DISCOVERY_JS__', DISCOVERY_JS)

def receipt_ranges(raw):
    """Reproduce ChatReadCounter::init's inclusive message-ID ranges.

    LINE event 60 starts a membership interval after param3; 55 advances its
    read position; 61 closes it. Keep IDs as Python integers (not JS doubles).
    An unavailable/unrecognized history must never masquerade as zero readers.
    """
    if not raw:
        return None
    try:
        history = json.loads(raw)
        if not isinstance(history, dict) or not history:
            return None
        readers = {}
        for events in history.values():
            if not isinstance(events, list):
                return None
            for event in events:
                member = event['param2']
                kind = int(event['type'])
                message_id = int(event['param3'])
                if not isinstance(member, str) or not member or kind not in (55, 60, 61):
                    return None
                ranges = readers.setdefault(member, [])
                if kind == 60:
                    ranges.append([message_id + 1, 0])
                elif ranges:
                    ranges[-1][1] = message_id
                else:
                    ranges.append([0, message_id])
        return readers or None
    except (ValueError, TypeError, KeyError):
        return None


def message_readers(row, readers):
    if str(row['mine']) != '1' or row['metadata'].get('UNSENT') or readers is None:
        return None
    try:
        message_id = int(row['id'])
    except (ValueError, TypeError):
        return None
    if message_id <= 0:
        return None
    return [member for member, intervals in readers.items()
            if any(start <= message_id <= end for start, end in intervals)]


class LineHistory:
    def __init__(self):
        self.session = None
        self.agent = None
        self.pid = None
        self.lease = None

    def connect(self):
        self.close()
        if frida.__version__ != FRIDA_VERSION:
            raise RuntimeError(f'종료 안정성 수정이 포함된 frida {FRIDA_VERSION}이 필요합니다. 새 EXE를 실행하세요.')
        device = frida.get_local_device()
        processes = [p for p in device.enumerate_processes() if p.name.lower() == "line.exe"]
        if len(processes) != 1:
            raise RuntimeError("로그인된 PC LINE 프로세스가 하나여야 합니다.")
        process = processes[0]
        image = Path(process_image_path(process.pid))
        with image.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != SUPPORTED_SHA256:
            raise RuntimeError("지원되지 않는 LINE 버전입니다. 내부 주소가 달라질 수 있어 연결하지 않았습니다.")
        try:
            self.lease = TargetLease(process.pid)
            reject_existing_agent(process.pid)
            self.pid = process.pid
            self.session = device.attach(process.pid)
            self.agent = self.session.create_script(AGENT)
            self.agent.load()
            return self.agent.exports_sync.connect()
        except Exception:
            self.close()
            raise

    def chats(self):
        rows = []
        while True:
            page = self.agent.exports_sync.chats(len(rows))
            rows.extend(page)
            if len(page) < 500:
                break
        for row in rows:
            row["unread"] = int(row["unread"] or 0)
            row["updated"] = int(row["updated"] or 0)
            if row["name"] == row["id"]:
                row["name"] = "이름 미저장 대화 · " + row["id"][-6:]
            try:
                last = json.loads(row.pop("lastMessage") or "{}")
                row["preview"] = str(last.get("text") or last.get("_text") or "") if isinstance(last, dict) else ""
            except (ValueError, TypeError):
                row["preview"] = ""
            latest_text = row.pop("latestText")
            if not row["preview"] and latest_text:
                row["preview"] = latest_text
        return rows

    def history(self, chat_id, cursor=None):
        result = self.agent.exports_sync.history(chat_id, cursor[0] if cursor else None, cursor[1] if cursor else None)
        readers = receipt_ranges(result.pop('receiptHistory'))
        names = {}
        if readers:
            members = list(readers)
            for start in range(0, len(members), 500):
                contacts = self.agent.exports_sync.reader_names(members[start:start + 500])
                names.update((contact['id'], contact['name']) for contact in contacts)
        for row in result["rows"]:
            row["time"] = int(row["time"] or 0)
            row["contentType"] = int(row["contentType"] or 0)
            try:
                row["metadata"] = json.loads(row["metadata"] or "{}")
            except (ValueError, TypeError):
                row["metadata"] = {}
            member_ids = message_readers(row, readers)
            row['readers'] = ([{'id': member, 'name': names.get(member)} for member in member_ids]
                              if member_ids is not None else None)
            row['readCount'] = len(member_ids) if member_ids is not None else None
        return result

    def close(self):
        # Called on the same serialized worker as all SQLite RPCs. Explicitly
        # finish script unload before detaching the agent, and keep references
        # if cleanup fails so the UI can report/retry instead of exiting anyway.
        if self.agent is not None:
            try:
                self.agent.unload()
            except frida.InvalidOperationError:
                pass  # The target or script has already gone away.
            self.agent = None
        if self.session is not None:
            try:
                self.session.detach()
            except frida.InvalidOperationError:
                pass
            self.session = None
        self.pid = None
        if self.lease is not None:
            self.lease.close()
            self.lease = None
