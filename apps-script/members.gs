/**
 * สมาชิกสะสมแต้ม — โค้ดเพิ่มสำหรับ Google Apps Script ของร้าน
 *
 * วิธีติดตั้ง
 * 1) เปิดโปรเจกต์ Apps Script เดิมของร้าน (ตัวที่ใช้กับ CLOUD_URL ใน index.html)
 *    แล้วเพิ่มไฟล์ใหม่ชื่อ members.gs วางโค้ดนี้ทั้งหมด
 * 2) ใน doPost เดิม หลังจากตรวจ token / ผู้ใช้แล้ว (จุดเดียวกับ action 'list' และ 'save')
 *    ให้เพิ่ม 2 บรรทัดนี้ ก่อนบรรทัดที่ตอบ error 'bad_action'
 *
 *      if (body.action === 'mlist') return json_(membersList_());
 *      if (body.action === 'msave') return json_(membersSave_(body.member, userName));
 *
 *    (ถ้าในสคริปต์เดิมใช้ชื่อฟังก์ชันตอบ JSON หรือชื่อตัวแปรผู้ใช้ต่างจากนี้ ให้เปลี่ยนตามของเดิม
 *     json_ คือฟังก์ชันที่คืน ContentService.createTextOutput(JSON.stringify(obj)))
 * 3) Deploy > Manage deployments > แก้ไข > New version (URL เดิมไม่เปลี่ยน)
 *
 * ข้อมูลเก็บในแท็บ "สมาชิก" หนึ่งแถวต่อหนึ่งคน (คอลัมน์ data เป็น JSON ทั้งก้อน)
 * คอลัมน์อื่นมีไว้ให้อ่านใน Sheet ได้ง่าย ไม่ต้องแก้มือ
 */
var MEMBER_SHEET = 'สมาชิก';
var MEMBER_HEAD = ['รหัส (เบอร์โทร)', 'ชื่อ', 'ทะเบียนรถ', 'แต้มคงเหลือ', 'แต้มที่จะหมดอายุเร็วสุด', 'แก้ไขล่าสุด', 'data'];

function memberSheet_() {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var sh = ss.getSheetByName(MEMBER_SHEET);
  if (!sh) {
    sh = ss.insertSheet(MEMBER_SHEET);
    sh.appendRow(MEMBER_HEAD);
    sh.setFrozenRows(1);
    sh.getRange('A:A').setNumberFormat('@');
  }
  return sh;
}

function membersList_() {
  var sh = memberSheet_(), n = sh.getLastRow();
  if (n < 2) return { ok: true, members: [] };
  var vals = sh.getRange(2, 7, n - 1, 1).getValues(), out = [];
  vals.forEach(function (r) { try { if (r[0]) out.push(JSON.parse(r[0])); } catch (e) {} });
  return { ok: true, members: out };
}

/** รวมรายการแต้มจากหลายเครื่องโดยไม่ทับกัน (ยึดรหัสรายการ, ยกเลิกแล้วคงยกเลิก) */
function memberMerge_(a, b) {
  if (!a) return b;
  var newer = (b.updated || 0) > (a.updated || 0) ? b : a, map = {}, order = [];
  (a.tx || []).concat(b.tx || []).forEach(function (t) {
    if (!t || !t.id) return;
    var o = map[t.id];
    if (!o) { order.push(t.id); map[t.id] = t; }
    else { var m = {}; for (var k in o) m[k] = o[k]; for (var k2 in t) m[k2] = t[k2]; m['void'] = !!(o['void'] || t['void']); map[t.id] = m; }
  });
  var res = {}; for (var k3 in newer) res[k3] = newer[k3];
  res.tx = order.map(function (id) { return map[id]; });
  res.updated = Math.max(a.updated || 0, b.updated || 0);
  return res;
}

function memberLedger_(m) {
  var tz = Session.getScriptTimeZone(), today = Utilities.formatDate(new Date(), tz, 'yyyy-MM-dd');
  var add24 = function (s) { var p = s.split('-'); return Utilities.formatDate(new Date(+p[0], +p[1] - 1 + 24, +p[2]), tz, 'yyyy-MM-dd'); };
  var ev = (m.tx || []).filter(function (t) { return t && !t['void']; }).sort(function (a, b) { return a.date < b.date ? -1 : a.date > b.date ? 1 : (a.t || 0) - (b.t || 0); });
  var lots = [];
  ev.forEach(function (t) {
    if (t.type === 'earn' && t.pts > 0) lots.push({ exp: add24(t.date), left: t.pts });
    else if (t.type === 'redeem') { var need = t.pts; lots.forEach(function (l) { if (!need || l.exp <= t.date || !l.left) return; var u = Math.min(l.left, need); l.left -= u; need -= u; }); }
  });
  var live = lots.filter(function (l) { return l.left > 0 && l.exp > today; });
  return { bal: live.reduce(function (s, l) { return s + l.left; }, 0), next: live.length ? live[0].left + ' แต้ม หมด ' + live[0].exp : '' };
}

function membersSave_(member, who) {
  if (!member || !member.id) return { ok: false, error: 'bad_member' };
  var lock = LockService.getScriptLock(); lock.waitLock(20000);
  try {
    var sh = memberSheet_(), n = sh.getLastRow(), row = 0, old = null;
    if (n >= 2) {
      var ids = sh.getRange(2, 1, n - 1, 1).getDisplayValues();
      for (var i = 0; i < ids.length; i++) if (String(ids[i][0]) === String(member.id)) { row = i + 2; break; }
      if (row) { try { old = JSON.parse(sh.getRange(row, 7).getValue()); } catch (e) {} }
    }
    var m = memberMerge_(old, member), l = memberLedger_(m);
    var line = [String(m.id), m.name || '', m.plate || '', l.bal, l.next, new Date(), JSON.stringify(m)];
    if (row) sh.getRange(row, 1, 1, line.length).setValues([line]); else sh.appendRow(line);
    return { ok: true, member: m };
  } finally { lock.releaseLock(); }
}
