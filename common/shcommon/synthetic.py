"""Deterministic SYNTHETIC data (fixed seed). The hospital, people and figures are fictional.
Every service seeds only its own slice of this dataset into its own database."""
import random
from datetime import date, timedelta

SEED = 20261217

DEPARTMENTS = [
    ("DEP-GM", "General Medicine", 500), ("DEP-DERM", "Dermatology", 600), ("DEP-CARD", "Cardiology", 900),
    ("DEP-ORTH", "Orthopaedics", 800), ("DEP-PAED", "Paediatrics", 550), ("DEP-ENT", "ENT", 600),
    ("DEP-NEURO", "Neurology", 950), ("DEP-ER", "Emergency", 1200),
]

_FIRST = ["Aarav", "Diya", "Kabir", "Meera", "Rohan", "Ananya", "Vihaan", "Isha", "Arjun", "Saanvi", "Reyansh",
          "Myra", "Advait", "Kiara", "Dhruv", "Aisha", "Vivaan", "Tara", "Neel", "Zoya", "Ishaan", "Riya",
          "Kian", "Anika", "Laksh", "Pari", "Yash", "Navya", "Atharv", "Sara"]
_LAST = ["Sharma", "Iyer", "Khan", "Patel", "Reddy", "Das", "Nair", "Gupta", "Menon", "Joshi", "Bose", "Rao",
         "Kulkarni", "Fernandes", "Chopra", "Mishra", "Pillai", "Banerjee", "Shetty", "Verma"]

DOCTORS = []
_r = random.Random(SEED)
for i, (code, name, _fee) in enumerate(DEPARTMENTS):
    for j in range(2):
        n = len(DOCTORS)
        DOCTORS.append({"id": f"D-{101 + n}", "name": f"Dr. {_FIRST[(n * 7) % 30]} {_LAST[(n * 3) % 20]}",
                        "department_id": code, "specialty": name, "room": f"OPD-{i + 1}{j + 1}"})


def patients(n: int = 40) -> list[dict]:
    r = random.Random(SEED + 1)
    out = []
    for i in range(n):
        dob = date(1950, 1, 1) + timedelta(days=r.randint(0, 25000))
        out.append({
            "id": f"P-{1001 + i}", "first_name": _FIRST[r.randint(0, 29)], "last_name": _LAST[r.randint(0, 19)],
            "date_of_birth": dob.isoformat(), "gender": r.choice(["female", "male"]),
            "phone": f"+91-90000{10000 + i:05d}", "email": f"patient{i + 1}@example.test",
            "address": f"{r.randint(1, 300)} Synthetic Lane, CityCare", "insurance_id": f"INS-{700000 + i}" if i % 3 else "",
            "insurer": "MockCare Insurance" if i % 3 else "",
        })
    return out


# allergies kept by EMR (patient id -> allergen classes)
ALLERGIES = {"P-1001": ["penicillin"], "P-1002": ["nsaid"], "P-1004": ["sulfa"], "P-1007": ["penicillin", "nsaid"]}

DRUGS = [
    # id, name, category, allergen_class, unit_price, stock, reorder, max_daily_mg, unit_mg
    ("DRG-AMOX", "Amoxicillin 500 mg", "antibiotic", "penicillin", 12.0, 400, 100, 3000, 500),
    ("DRG-AZI", "Azithromycin 500 mg", "antibiotic", "", 35.0, 150, 40, 500, 500),
    ("DRG-CLARI", "Clarithromycin 500 mg", "antibiotic", "", 40.0, 60, 30, 1000, 500),
    ("DRG-PARA", "Paracetamol 500 mg", "analgesic", "", 2.0, 2000, 300, 4000, 500),
    ("DRG-IBU", "Ibuprofen 400 mg", "analgesic", "nsaid", 4.0, 800, 150, 2400, 400),
    ("DRG-ASP", "Aspirin 75 mg", "antiplatelet", "nsaid", 1.5, 900, 150, 300, 75),
    ("DRG-WARF", "Warfarin 5 mg", "anticoagulant", "", 6.0, 120, 40, 15, 5),
    ("DRG-METF", "Metformin 500 mg", "antidiabetic", "", 3.0, 1000, 200, 2550, 500),
    ("DRG-SIMV", "Simvastatin 20 mg", "statin", "", 8.0, 300, 80, 40, 20),
    ("DRG-AMLO", "Amlodipine 5 mg", "antihypertensive", "", 5.0, 500, 100, 10, 5),
    ("DRG-COTRI", "Co-trimoxazole 960 mg", "antibiotic", "sulfa", 9.0, 100, 30, 1920, 960),
    ("DRG-CETI", "Cetirizine 10 mg", "antihistamine", "", 2.5, 600, 100, 10, 10),
    ("DRG-HCORT", "Hydrocortisone cream 1%", "dermatological", "", 45.0, 25, 30, 0, 0),
    ("DRG-OMEP", "Omeprazole 20 mg", "antacid", "", 4.0, 700, 120, 40, 20),
]

# drug interaction pairs (also described, with sources, in the RAG knowledge base)
INTERACTIONS = [
    ("DRG-WARF", "DRG-ASP", "major", "Increased bleeding risk", "KB-DRUG-001"),
    ("DRG-WARF", "DRG-IBU", "major", "Increased bleeding risk and GI bleeding", "KB-DRUG-001"),
    ("DRG-SIMV", "DRG-CLARI", "major", "Raised statin levels - risk of myopathy", "KB-DRUG-002"),
    ("DRG-ASP", "DRG-IBU", "moderate", "Ibuprofen may reduce the antiplatelet effect of aspirin", "KB-DRUG-003"),
    ("DRG-WARF", "DRG-CLARI", "moderate", "May increase anticoagulant effect", "KB-DRUG-001"),
]

LAB_TESTS = [
    # code, name, group, unit, low, high, crit_low, crit_high, price
    ("HB", "Haemoglobin", "haematology", "g/dL", 12.0, 16.0, 7.0, 20.0, 150),
    ("WBC", "White cell count", "haematology", "x10^9/L", 4.0, 11.0, 2.0, 30.0, 150),
    ("PLT", "Platelets", "haematology", "x10^9/L", 150, 400, 50, 1000, 150),
    ("GLU", "Glucose (fasting)", "biochemistry", "mg/dL", 70, 110, 40, 400, 120),
    ("K", "Potassium", "biochemistry", "mmol/L", 3.5, 5.1, 2.8, 6.2, 200),
    ("NA", "Sodium", "biochemistry", "mmol/L", 135, 145, 120, 160, 200),
    ("CREAT", "Creatinine", "biochemistry", "mg/dL", 0.6, 1.2, 0.2, 5.0, 220),
    ("TROP", "Troponin I", "cardiac", "ng/mL", 0.0, 0.04, -1, 0.4, 900),
    ("CRP", "C-reactive protein", "immunology", "mg/L", 0.0, 5.0, -1, 200, 350),
]

WARDS = [("W-GEN-A", "General Ward A", 10, 2500), ("W-GEN-B", "General Ward B", 10, 2500),
         ("W-ICU", "Intensive Care", 4, 9000), ("W-PAED", "Paediatric Ward", 6, 3000)]

# demo users: username -> (role, display, patient_id, doctor_id)
USERS = {
    "patient1": ("patient", "Patient One (synthetic)", "P-1001", None),
    "patient2": ("patient", "Patient Two (synthetic)", "P-1002", None),
    "reception1": ("receptionist", "Front Desk", None, None),
    "doctor1": ("doctor", DOCTORS[0]["name"], None, DOCTORS[0]["id"]),
    "doctor2": ("doctor", DOCTORS[2]["name"], None, DOCTORS[2]["id"]),
    "nurse1": ("nurse", "Ward Nurse", None, None),
    "labtech1": ("lab_technician", "Lab Technician", None, None),
    "pharmacist1": ("pharmacist", "Pharmacist", None, None),
    "billing1": ("billing_officer", "Billing Officer", None, None),
    "admin1": ("administrator", "Hospital Administrator", None, None),
    "sre1": ("sre", "Site Reliability Engineer", None, None),
}
SERVICE_ACCOUNTS = ["patient", "doctor-staff", "appointment", "emr", "lab", "pharmacy", "billing", "bed-ward",
                    "notification", "gateway", "orchestrator", "concierge", "triage", "clinical-docs", "lab-results",
                    "pharmacy-safety", "billing-insurance", "operations"]
