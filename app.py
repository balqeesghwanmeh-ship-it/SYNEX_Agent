import os
from fastapi.responses import FileResponse
import json
import sqlite3
import uuid
import smtplib
from email.message import EmailMessage
from datetime import datetime
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel
from dotenv import load_dotenv
from google import genai
from google.genai import types
from tools import evaluate_afforestation_sites

load_dotenv()
api_key = os.getenv("GEMINI_API_KEY")
if not api_key:
    raise ValueError("يرجى وضع GEMINI_API_KEY داخل ملف .env")

client = genai.Client(api_key=api_key)

app = FastAPI(title="SYNEX Autonomous Afforestation & Hydraulic Agent")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

DB_FILE = "synex_plans.db"

def init_db():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS plans (
            plan_id TEXT PRIMARY KEY,
            status TEXT,
            region TEXT,
            plan_data TEXT,
            agent_reasoning TEXT,
            created_at TEXT
        )
    """)
    conn.commit()
    conn.close()

init_db()

# إضافة إحداثيات المركز (center_lat, center_lon) ليتمكن المحكم من تجربة أي منطقة جديدة
class PlanRequest(BaseModel):
    region_name: str = "غابات دبين - عجلون"
    center_lat: float = 32.2420
    center_lon: float = 35.8383
    water_budget_m3: float = 8500.0
    target_trees: int = 12500

class ApproveRequest(BaseModel):
    plan_id: str
    decision: str
    recipient_email: str | None = None

def generate_work_order_html(plan_id: str, region: str, summary: dict) -> str:
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    return f"""<!DOCTYPE html>
<html lang="ar" dir="rtl">
<head>
<meta charset="UTF-8">
<title>أمر عمل هندسي - SYNEX ({plan_id})</title>
<style>
  body {{ font-family: 'Segoe UI', Tahoma, sans-serif; padding: 30px; color: #1e293b; background: #f8fafc; }}
  .box {{ background: #ffffff; border: 2px solid #0f766e; border-radius: 10px; padding: 24px; max-width: 750px; margin: auto; box-shadow: 0 4px 12px rgba(0,0,0,0.06); }}
  h1 {{ color: #0f766e; margin-top: 0; border-bottom: 2px solid #ccfbf1; padding-bottom: 10px; }}
  table {{ width: 100%; border-collapse: collapse; margin-top: 15px; }}
  th, td {{ border: 1px solid #cbd5e1; padding: 10px; text-align: right; }}
  th {{ background: #f1f5f9; width: 42%; }}
  .stamp {{ margin-top: 25px; padding: 12px; background: #dcfce7; color: #15803d; border-radius: 6px; font-weight: bold; text-align: center; }}
</style>
</head>
<body>
<div class="box">
  <h1>أمر عمل هندسي رسمي — مشروع SYNEX</h1>
  <table>
    <tr><th>رقم الخطة (Plan ID)</th><td>{plan_id}</td></tr>
    <tr><th>المنطقة المستهدفة</th><td>{region}</td></tr>
    <tr><th>تاريخ ووقت الاعتماد</th><td>{now}</td></tr>
    <tr><th>عدد الأشجار الموزعة</th><td>{summary.get('allocated_trees', '-')} شجرة</td></tr>
    <tr><th>إجمالي طاقة الضخ</th><td>{summary.get('total_energy_kwh', '-')} kWh</td></tr>
    <tr><th>التكلفة التشغيلية المقدرة</th><td>{summary.get('total_cost_jod', '-')} دينار أردني</td></tr>
    <tr><th>الكربون المحتجز (10 سنوات)</th><td>{summary.get('estimated_carbon_tco2e', '-')} طن CO2e</td></tr>
  </table>
  <div class="stamp">تمت المراجعة والاعتماد البشري (Human-in-the-Loop) — جاهز للتنفيذ الميداني</div>
</div>
</body>
</html>"""

def send_plan_email(recipient: str, plan_id: str, region: str, summary: dict, geojson_path: str):
    sender = os.getenv("EMAIL_SENDER")
    password = os.getenv("EMAIL_APP_PASSWORD")
    if not sender or not password:
        return False, "لم يتم إرسال الإيميل (يرجى التأكد من EMAIL_SENDER و EMAIL_APP_PASSWORD في ملف .env)."

    msg = EmailMessage()
    msg["Subject"] = f"خطة التشجير المعتمدة - SYNEX ({region} | {plan_id})"
    msg["From"] = f"SYNEX Agent <{sender}>"
    msg["To"] = recipient.strip()
    msg.set_content(
        f"مرحباً،\n\n"
        f"تم اعتماد خطة التشجير رقم ({plan_id}) لمنطقة: {region}.\n\n"
        f"ملخص الأرقام الهندسية:\n"
        f"- عدد الأشجار الموزعة: {summary.get('allocated_trees', '-')} شجرة\n"
        f"- إجمالي طاقة الضخ: {summary.get('total_energy_kwh', '-')} kWh\n"
        f"- التكلفة التشغيلية: {summary.get('total_cost_jod', '-')} دينار أردني\n"
        f"- الكربون المحتجز (10 سنوات): {summary.get('estimated_carbon_tco2e', '-')} طن\n\n"
        f"المرفقات:\n"
        f"1. ملف الخريطة التنفيذية (GeoJSON).\n"
        f"2. أمر العمل الهندسي الرسمي (HTML قابل للطباعة كـ PDF).\n\n"
        f"فريق SYNEX"
    )

    if geojson_path and os.path.exists(geojson_path):
        with open(geojson_path, "rb") as f:
            msg.add_attachment(
                f.read(),
                maintype="application",
                subtype="geo+json",
                filename=os.path.basename(geojson_path),
            )

    html_report = generate_work_order_html(plan_id, region, summary).encode("utf-8")
    msg.add_attachment(
        html_report,
        maintype="text",
        subtype="html",
        filename=f"work_order_{plan_id}.html",
    )

    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as smtp:
        smtp.login(sender.strip(), password.replace(" ", ""))
        smtp.send_message(msg)

    return True, f"تم إرسال الخطة والمرفقات إلى {recipient.strip()} بنجاح!"

@app.post("/api/plan")
def create_afforestation_plan(req: PlanRequest):
    prompt = f"""
    أنت الوكيل الذكي المستقل لمشروع SYNEX للتخطيط المكاني للتشجير وكفاءة طاقة الضخ الهيدروليكي في الأردن.
    الهدف المطلوب: تخطيط تشجير {req.target_trees} شجرة في منطقة ({req.region_name}) عند الإحداثيات ({req.center_lat}, {req.center_lon}) ضمن ميزانية مياه قصوى {req.water_budget_m3} متر مكعب.
    استخدم أداة evaluate_afforestation_sites لتقييم المواقع وحساب الرفع الهيدروليكي وطاقة الضخ (kWh) والتكلفة، ثم قدّم ملخصاً هندسياً واضحاً للمشرف البشري لاعتماد الخطة.

    تعليمات مهمة جداً للتقرير:
1. يجب أن تذكر في تقريرك النصي جميع المواقع الأربعة التي تم فحصها بالاسم والسبب (المواقع المقبولة والمُخصصة بالأشجار، والموقع المقبول كاحتياطي بـ 0 شجرة مثل Site-C، والموقع المرفوض هندسياً مثل Site-D). يُمنع اختصار أو تجاهل أي موقع.
2. اكتب الوحدات والأرقام بشكل نصي عربي/إنجليزي عادي (مثل: م، م³، درجة °، kWh، JOD، tCO2e) وتجنب استخدام صيغ LaTeX أو رموز \\text و $.
    """

    response = client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=prompt,
        config=types.GenerateContentConfig(
            tools=[evaluate_afforestation_sites],
            temperature=0.2,
        ),
    )

    plan_result = evaluate_afforestation_sites(
        region_name=req.region_name,
        water_budget_m3=req.water_budget_m3,
        target_trees=req.target_trees,
        center_lat=req.center_lat,
        center_lon=req.center_lon,
    )

    plan_id = str(uuid.uuid4())[:8]
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute(
        "INSERT INTO plans VALUES (?, ?, ?, ?, ?, ?)",
        (
            plan_id,
            "PENDING_APPROVAL",
            req.region_name,
            json.dumps(plan_result, ensure_ascii=False),
            response.text,
            datetime.now().isoformat(),
        ),
    )
    conn.commit()
    conn.close()

    return {
        "plan_id": plan_id,
        "status": "PENDING_APPROVAL",
        "message": "توقف الوكيل بانتظار الموافقة البشرية قبل تصدير ملف التنفيذ أو حفظ الخطة نهائياً.",
        "agent_reasoning": response.text,
        "data": plan_result,
    }

@app.post("/api/approve")
def approve_plan(req: ApproveRequest):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT status, region, plan_data FROM plans WHERE plan_id = ?", (req.plan_id,))
    row = c.fetchone()

    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="رقم الخطة غير موجود")

    if req.decision.upper() != "APPROVE":
        c.execute("UPDATE plans SET status = 'REJECTED' WHERE plan_id = ?", (req.plan_id,))
        conn.commit()
        conn.close()
        return {"plan_id": req.plan_id, "status": "REJECTED", "message": "تم رفض الخطة بناءً على قرار المشرف."}

    region_name = row[1]
    plan_data = json.loads(row[2])

    features = []
    for site in plan_data.get("accepted_sites", []):
        features.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [site["lon"], site["lat"]]},
            "properties": {
                "site_id": site["id"],
                "allocated_trees": site["allocated_trees"],
                "h_total_m": site["h_total_m"],
                "energy_kwh": site["energy_kwh"],
                "cost_jod": site["cost_jod"],
                "ndvi": site["ndvi"],
                "ndmi": site["ndmi"],
            },
        })

    geojson_output = {"type": "FeatureCollection", "features": features}
    output_filename = f"afforestation_plan_{req.plan_id}.geojson"
    with open(output_filename, "w", encoding="utf-8") as f:
        json.dump(geojson_output, f, ensure_ascii=False, indent=2)

    c.execute("UPDATE plans SET status = 'APPROVED' WHERE plan_id = ?", (req.plan_id,))
    conn.commit()
    conn.close()

    email_status = ""
    if req.recipient_email and req.recipient_email.strip():
        try:
            _, email_status = send_plan_email(
                recipient=req.recipient_email,
                plan_id=req.plan_id,
                region=region_name,
                summary=plan_data,
                geojson_path=output_filename,
            )
        except Exception as e:
            email_status = f"تم الاعتماد، لكن تعذّر إرسال الإيميل: {str(e)}"

    final_msg = f"تم اعتماد الخطة وتوليد ملف {output_filename}."
    if email_status:
        final_msg += f" | {email_status}"

    return {
        "plan_id": req.plan_id,
        "status": "APPROVED",
        "message": final_msg,
        "geojson_file": output_filename,
        "geojson_content": geojson_output,
    }

@app.get("/api/download/{plan_id}")
def download_geojson(plan_id: str):
    filename = f"afforestation_plan_{plan_id}.geojson"
    if not os.path.exists(filename):
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(path=filename, filename=filename, media_type="application/geo+json")