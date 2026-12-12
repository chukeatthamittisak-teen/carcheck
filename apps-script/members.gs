/**
 * สมาชิกสะสมแต้ม — โค้ดเพิ่มสำหรับ Google Apps Script ของร้าน
 *
 * วิธีติดตั้ง
 * 1) เปิดโปรเจกต์ Apps Script เดิมของร้าน (ตัวที่ใช้กับ CLOUD_URL ใน index.html)
 *    แล้วเพิ่มไฟล์ใหม่ชื่อ members.gs วางโค้ดนี้ทั้งหมด
 * 2) ใน doPost เดิม ต้องเพิ่ม 2 จุด
 *
 *    (ก) บรรทัดนี้ "ก่อน" จุดที่ตรวจ token — เพราะลูกค้าที่สแกน QR ไม่ได้เข้าสู่ระบบ
 *        ลูกค้าเห็นได้แค่แต้มของบัตรตัวเอง (ต้องมีรหัสลับในลิงก์ QR) เบอร์โทรถูกปิดบางส่วน
 *
 *      if (body.action === 'mcard') return json_(membersCard_(body.key));
 *
 *    (ข) 3 บรรทัดนี้ "หลัง" ตรวจ token / ผู้ใช้แล้ว (จุดเดียวกับ action 'list' และ 'save')
 *        ก่อนบรรทัดที่ตอบ error 'bad_action'
 *
 *      if (body.action === 'mlist') return json_(membersList_());
 *      if (body.action === 'msave') return json_(membersSave_(body.member, userName));
 *      if (body.action === 'rsave') return json_(receiptSave_(body.receipt, userName));
 *
 *    (ถ้าในสคริปต์เดิมใช้ชื่อฟังก์ชันตอบ JSON หรือชื่อตัวแปรผู้ใช้ต่างจากนี้ ให้เปลี่ยนตามของเดิม
 *     json_ คือฟังก์ชันที่คืน ContentService.createTextOutput(JSON.stringify(obj)))
 * 3) Deploy > Manage deployments > แก้ไข > New version (URL เดิมไม่เปลี่ยน)
 *
 * ข้อมูลใบเสร็จเก็บในแท็บ "ใบเสร็จ" หนึ่งแถวต่อหนึ่งใบ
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

/** หน้าบัตรสมาชิกของลูกค้า (สแกน QR) — ไม่ต้องเข้าสู่ระบบ คืนเฉพาะข้อมูลที่ลูกค้าควรเห็น */
function membersCard_(key) {
  key = String(key || '');
  if (key.length < 8) return { ok: false, error: 'not_found' };
  var all = membersList_().members;
  for (var i = 0; i < all.length; i++) {
    var m = all[i];
    if (m && m.key === key && !m.del) {
      var d = String(m.tel || '').replace(/\D/g, '');
      return { ok: true, member: {
        name: m.name || '', plate: m.plate || '',
        tel: d.length > 4 ? d.slice(0, 3) + 'xxx' + d.slice(-4) : d,
        tx: (m.tx || []).filter(function (t) { return t && !t['void']; }).map(function (t) {
          return { id: t.id, type: t.type, date: t.date, bill: t.bill, amt: t.amt, disc: t.disc, pts: t.pts, t: t.t };
        })
      } };
    }
  }
  return { ok: false, error: 'not_found' };
}

/** เก็บใบเสร็จที่ออกจากหน้า members.html ลงแท็บ "ใบเสร็จ" */
function receiptSave_(r, who) {
  if (!r || !r.no) return { ok: false, error: 'bad_receipt' };
  var ss = SpreadsheetApp.getActiveSpreadsheet(), sh = ss.getSheetByName('ใบเสร็จ');
  if (!sh) {
    sh = ss.insertSheet('ใบเสร็จ');
    sh.appendRow(['เลขที่', 'วันที่', 'ลูกค้า', 'เบอร์โทร', 'ทะเบียน', 'ใบงาน', 'รายการ', 'รวม', 'ส่วนลด', 'ยอดสุทธิ', 'ชำระโดย', 'แต้มที่ได้', 'แต้มที่ใช้', 'แต้มคงเหลือ', 'ผู้รับเงิน', 'บันทึกเมื่อ', 'data']);
    sh.setFrozenRows(1);
    sh.getRange('A:A').setNumberFormat('@'); sh.getRange('D:D').setNumberFormat('@');
  }
  var items = (r.items || []).map(function (i) { return i.d + ' x' + i.q + ' = ' + (i.q * i.u); }).join('\n');
  var m = r.member || {};
  sh.appendRow([r.no, r.date, r.name || '', r.tel || '', r.plate || '', r.job || '', items, r.sub, r.disc, r.net, r.pay,
    m.earn || 0, m.used || 0, m.after === undefined ? '' : m.after, r.by || who || '', new Date(), JSON.stringify(r)]);
  return { ok: true };
}
