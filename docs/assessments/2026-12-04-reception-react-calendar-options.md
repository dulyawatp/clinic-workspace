# ตัวเลือก React สำหรับตารางนัดวันนี้

**โจทย์:** มุมมองวันเดียวบนแกนเวลาร่วมแบบ Teams หรือ Google Calendar รวมเฉพาะนัดที่ Reception มีสิทธิ์เห็น ไม่แยกคอลัมน์ตามแพทย์ แอปใช้ React/React DOM `^18.3.1` (`app/package.json`)

| ตัวเลือก | สิ่งที่ยืนยัน | ข้อจำกัดในการนำมาใช้ |
|---|---|---|
| **FullCalendar Standard v7 — แนะนำเมื่อใช้ไลบรารีสำหรับปฏิทินเต็มรูปแบบ** | [`@fullcalendar/react@7.1.5`](https://registry.npmjs.org/%40fullcalendar%2Freact/7.1.5) เป็น MIT และประกาศ peer dependencies รองรับ React/React DOM 18 มี `@fullcalendar/react/timegrid` สำหรับ [`timeGridDay`](https://fullcalendar.io/docs/timegrid-view), [เส้นเวลาปัจจุบัน](https://fullcalendar.io/docs/nowIndicator), [เขตเวลา](https://fullcalendar.io/docs/timeZone), [การซ้อนรายการ](https://fullcalendar.io/docs/slotEventOverlap), [การโฟกัสรายการ](https://fullcalendar.io/docs/eventInteractive) และ [locale ภาษาไทย](https://unpkg.com/@fullcalendar/react@7.1.5/locales/th.js) มุมมองนี้ไม่ต้องใช้ [Premium](https://fullcalendar.io/license) | v7 ใช้ `temporal-polyfill` และแยกธีมออกจากโครง ไม่เอา `@fullcalendar/timegrid` v6 มาผสมกับ v7 ต้องทดสอบหน้าตา ไทย/อังกฤษ การกดด้วยคีย์บอร์ด และเวลาของคลินิกกับแอปจริงก่อนเลือกใช้ |
| **React Big Calendar** | [แพ็กเกจ v1.20.0](https://registry.npmjs.org/react-big-calendar/1.20.0) เป็น MIT และประกาศรองรับ React 18; [เอกสารโครงการ](https://github.com/bigcalendar/react-big-calendar) มี Day/Week/Agenda, date localizer และตัวเลือกจัดรายการซ้อน | ต้องเลือก localizer และพิสูจน์การแสดงผลเขตเวลาคลินิก ภาษาไทย และการเข้าถึงด้วยคีย์บอร์ดเอง |
| **Schedule-X** | [React wrapper v4.1.0](https://registry.npmjs.org/%40schedule-x%2Freact/4.1.0) เป็น MIT และประกาศรองรับ React 18; มี [ภาษา/เขตเวลา](https://schedule-x.dev/docs/calendar/language) และ [ปลั๊กอินเส้นเวลาปัจจุบัน](https://schedule-x.dev/docs/calendar/plugins/current-time) | ต้องตรวจ locale ภาษาไทย คีย์บอร์ด และความเข้ากันได้ของ Temporal/ปลั๊กอินในรุ่นที่จะใช้ |
| **แกนเวลาแบบ React โดยไม่เพิ่มไลบรารี** | จัดนัดตามเวลาเริ่มในแกนเดียว จัดกลุ่มนัดที่เริ่มพร้อมกัน และใช้รายการที่กดเปิดได้บนมือถือและคีย์บอร์ด | ไม่มีปฏิทินเต็มรูปแบบให้ใช้ทันที ต้องสร้างเฉพาะแกนและการจัดกลุ่มเอง เหมาะกับข้อมูลที่รู้เฉพาะเวลาเริ่ม |

**ข้อเสนอ:** ให้ FullCalendar Standard v7 เป็นตัวเลือกแรกหากต้องการปฏิทินเต็มรูปแบบ แต่รุ่นแรกใช้แกนเวลา React แบบเบาได้ตรงกว่าถ้าข้อมูลยังมีแค่วันและเวลาเริ่ม ให้แสดงจุดนัด ไม่สร้างความยาวหรือเวลาว่างขึ้นเอง `reception_queue` คืน `clinic_date` จาก Frappe และนัดของวันนั้นในขอบเขตสิทธิ์ (`frappe-apps/clinic_ui/clinic_ui/endpoints/appointments.py:842–903`) แต่วันที่นั้นไม่ใช่หลักฐานของเขตเวลาหรือนาฬิกาปัจจุบัน งดเส้น “ตอนนี้” จนกว่ายืนยันแหล่งเวลาได้

ตรวจเฉพาะเอกสารปัจจุบันและ npm metadata ยังไม่ได้ติดตั้งหรือทดสอบแพ็กเกจในแอปจริง
