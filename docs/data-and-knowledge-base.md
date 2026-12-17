# Synthetic Data and Knowledge Base

> **All data in this project is synthetic and fictional.** CityCare Multi-Specialty Hospital, its patients, doctors, staff, tariffs, drug reference values, lab ranges and insurer (MockCare) are invented for this case study. None of it is real clinical guidance, and nothing here relates to a real person. Phone numbers use a reserved fake pattern, and email addresses use the reserved `example.test` domain.

## 1. Synthetic data generator

**Source:** `common/shcommon/synthetic.py`. The generator is deterministic, with fixed seed `SEED = 20261217`, so every environment gets the same dataset.

**Seeding:** there is no separate seeding job. Each service seeds **only its own slice** into its own database from its start-up hook (`on_startup` in `create_app`) after migrations have run. Seeding is idempotent: it is skipped if the table already has data. The one exception is doctor slots, which are topped up to cover the next 14 days.

| Dataset | Contents | Seeded by (database) |
|---|---|---|
| `DEPARTMENTS` | 8 departments with consultation fees (INR): DEP-GM General Medicine 500, DEP-DERM Dermatology 600, DEP-CARD Cardiology 900, DEP-ORTH Orthopaedics 800, DEP-PAED Paediatrics 550, DEP-ENT ENT 600, DEP-NEURO Neurology 950, DEP-ER Emergency 1200 | doctor-staff (`doctor_staff`). The fees are also read by billing for consultation charges. |
| `DOCTORS` | 16 doctors, two per department (table below) | doctor-staff |
| Slots | Generated from the doctors: Monday to Saturday, 09:00–11:30 and 14:00–16:00 every 30 minutes, for the next 14 days | doctor-staff (on every start) |
| `patients(40)` | `P-1001`–`P-1040`. Random names from fixed lists, date of birth 1950–2018, gender, phone `+91-90000NNNNN`, email `patientN@example.test`, address "… Synthetic Lane". Two of every three patients have MockCare insurance (`INS-7000NN`); P-1001, P-1004, … (every third) have none, which exercises the claim pre-check blocker. Consent is all granted by default. | patient (`patient`) |
| `ALLERGIES` | P-1001 penicillin; P-1002 nsaid; P-1004 sulfa; P-1007 penicillin + nsaid (severity high) | emr (`emr`) |
| `DRUGS` | 14 drugs with category, allergen class, unit price, stock, reorder level, maximum daily dose and unit strength. For example DRG-AMOX (penicillin), DRG-IBU and DRG-ASP (nsaid), DRG-COTRI (sulfa), DRG-WARF, DRG-SIMV, DRG-CLARI. DRG-HCORT starts below its reorder level, which raises a stock alert. | pharmacy (`pharmacy`); emr uses the drug ids and names for validation |
| `INTERACTIONS` | 5 pairs with severity and knowledge-base source: WARF+ASP (major, KB-DRUG-001), WARF+IBU (major, KB-DRUG-001), SIMV+CLARI (major, KB-DRUG-002), ASP+IBU (moderate, KB-DRUG-003), WARF+CLARI (moderate, KB-DRUG-001) | pharmacy |
| `LAB_TESTS` | 9 tests with unit, reference range, critical limits and price (table below) | lab (`lab`); emr validates test codes |
| `WARDS` | W-GEN-A and W-GEN-B (10 beds each, INR 2,500/day), W-ICU (4 beds, INR 9,000/day), W-PAED (6 beds, INR 3,000/day); bed ids `<ward>-NN` | bed-ward (`bed_ward`) |
| `USERS` | 11 demo users (below) | identity (`identity`), only when `DEMO_USER_PASSWORD` is set |
| `SERVICE_ACCOUNTS` | `svc-<name>` (role `service`) for each service and agent | identity, only when `SERVICE_ACCOUNT_PASSWORD` is set |

### Doctors
| Id | Name | Department | Room |
|---|---|---|---|
| D-101 | Dr. Aarav Sharma | DEP-GM | OPD-11 |
| D-102 | Dr. Isha Patel | DEP-GM | OPD-12 |
| D-103 | Dr. Dhruv Nair | DEP-DERM | OPD-21 |
| D-104 | Dr. Riya Joshi | DEP-DERM | OPD-22 |
| D-105 | Dr. Atharv Kulkarni | DEP-CARD | OPD-31 |
| D-106 | Dr. Ananya Mishra | DEP-CARD | OPD-32 |
| D-107 | Dr. Advait Shetty | DEP-ORTH | OPD-41 |
| D-108 | Dr. Zoya Iyer | DEP-ORTH | OPD-42 |
| D-109 | Dr. Yash Reddy | DEP-PAED | OPD-51 |
| D-110 | Dr. Meera Gupta | DEP-PAED | OPD-52 |
| D-111 | Dr. Reyansh Bose | DEP-ENT | OPD-61 |
| D-112 | Dr. Tara Fernandes | DEP-ENT | OPD-62 |
| D-113 | Dr. Laksh Pillai | DEP-NEURO | OPD-71 |
| D-114 | Dr. Diya Verma | DEP-NEURO | OPD-72 |
| D-115 | Dr. Arjun Khan | DEP-ER | OPD-81 |
| D-116 | Dr. Aisha Das | DEP-ER | OPD-82 |

### Lab tests (reference and critical limits)
| Code | Test | Group | Unit | Normal range | Critical low / high | Price (INR) |
|---|---|---|---|---|---|---|
| HB | Haemoglobin | haematology | g/dL | 12.0–16.0 | 7.0 / 20.0 | 150 |
| WBC | White cell count | haematology | x10^9/L | 4.0–11.0 | 2.0 / 30.0 | 150 |
| PLT | Platelets | haematology | x10^9/L | 150–400 | 50 / 1000 | 150 |
| GLU | Glucose (fasting) | biochemistry | mg/dL | 70–110 | 40 / 400 | 120 |
| K | Potassium | biochemistry | mmol/L | 3.5–5.1 | 2.8 / 6.2 | 200 |
| NA | Sodium | biochemistry | mmol/L | 135–145 | 120 / 160 | 200 |
| CREAT | Creatinine | biochemistry | mg/dL | 0.6–1.2 | 0.2 / 5.0 | 220 |
| TROP | Troponin I | cardiac | ng/mL | 0.0–0.04 | – / 0.4 | 900 |
| CRP | C-reactive protein | immunology | mg/L | 0.0–5.0 | – / 200 | 350 |

### Demo users and roles
| Username | Role | Linked record |
|---|---|---|
| `patient1` | patient | P-1001 |
| `patient2` | patient | P-1002 |
| `reception1` | receptionist | – |
| `doctor1` | doctor | D-101 (General Medicine) |
| `doctor2` | doctor | D-103 (Dermatology) |
| `nurse1` | nurse | – |
| `labtech1` | lab_technician | – |
| `pharmacist1` | pharmacist | – |
| `billing1` | billing_officer | – |
| `admin1` | administrator | – |
| `sre1` | sre | – |

**Passwords are not stored in the repository, the documentation or the code.** All demo users share one password, taken from the environment variable `DEMO_USER_PASSWORD`:
- Locally it is generated into the git-ignored `.env` by `scripts/local-env.sh`.
- In Azure it is the Key Vault secret **`demo-user-password`**, injected into the identity Container App as a secret reference.

Service accounts use `SERVICE_ACCOUNT_PASSWORD` (Key Vault secret `service-account-password`). Identity stores only bcrypt hashes. The test and evaluation harness (`tests/gw.py`) reads the password from the environment or `.env` and never prints it.

### Data generated at runtime
Appointments, encounters, orders, results, prescriptions, invoices and so on are created by using the system: through the UI, the end-to-end scenarios in `tests/e2e/scenarios.py`, the load test in `tests/load/locustfile.py` and the drills in `scripts/drills.py`. All of it is built from the synthetic patients above.

## 2. Knowledge base (RAG sources)

**Source file:** `data/kb/knowledge_base.json`. It holds 25 passages, each with `source_id`, `category`, `title` and `content`. The `source_id` is the citation key the agents show, for example `[KB-TRIAGE-002]`. All passages are **synthetic** reference text written for this case study. They are not real clinical guidelines, formularies or insurer rules.

| source_id | Category | Title | Used by |
|---|---|---|---|
| KB-FAQ-001 | faq | Visiting hours and visitor policy | Concierge |
| KB-FAQ-002 | faq | Departments and OPD timings | Concierge |
| KB-FAQ-003 | faq | Booking, rescheduling and cancelling appointments | Concierge |
| KB-FAQ-004 | faq | What to bring to your appointment | Concierge |
| KB-FAQ-005 | faq | Insurance and cashless treatment | Concierge |
| KB-FAQ-006 | faq | Parking, pharmacy and canteen | Concierge |
| KB-FAQ-007 | faq | Lab reports and results | Concierge |
| KB-FAQ-008 | faq | Privacy of your health information | Concierge |
| KB-POLICY-001 | faq | Discharge process | Concierge |
| KB-TRIAGE-001 | triage | Triage protocol - emergency red flags (synthetic) | Triage |
| KB-TRIAGE-002 | triage | Triage protocol - urgent (seen within 1 hour) | Triage |
| KB-TRIAGE-003 | triage | Triage protocol - routine (OPD) | Triage |
| KB-DRUG-001 | drug | Warfarin interactions (reference excerpt) | Pharmacy Safety; `interactions.source` |
| KB-DRUG-002 | drug | Statin and macrolide interaction | Pharmacy Safety; `interactions.source` |
| KB-DRUG-003 | drug | Aspirin and ibuprofen | Pharmacy Safety; `interactions.source` |
| KB-DRUG-004 | drug | Penicillin allergy and beta-lactams | Pharmacy Safety (allergy warning) |
| KB-DRUG-005 | drug | NSAID hypersensitivity | Pharmacy Safety (allergy warning) |
| KB-DRUG-006 | drug | Sulfonamide allergy | Pharmacy Safety (allergy warning) |
| KB-DRUG-007 | drug | Adult maximum daily dose reference (synthetic table) | Pharmacy Safety (dose warning) |
| KB-LAB-001 | lab | Complete blood count explained | Lab Results |
| KB-LAB-002 | lab | Electrolytes and kidney tests explained | Lab Results |
| KB-LAB-003 | lab | Glucose, CRP and troponin explained | Lab Results |
| KB-LAB-004 | lab | Critical value policy (synthetic) | Lab Results |
| KB-TARIFF-001 | billing | Tariff summary (synthetic) | Billing and Insurance |
| KB-TARIFF-002 | billing | Claim rules for MockCare Insurance (synthetic) | Billing and Insurance; billing pre-check `rules_source` |

Agents filter retrieval by category: triage uses `triage`, pharmacy-safety uses `drug`, lab-results uses `lab` and billing-insurance uses `billing`. The concierge searches without a filter.

### Indexing
The indexer is `data/kb/index_kb.py`. It runs once per environment, and again whenever the JSON changes:

```bash
SEARCH_ENDPOINT=https://<search>.search.windows.net AOAI_ENDPOINT=https://<foundry>.openai.azure.com \
EMBED_DEPLOYMENT=embed python data/kb/index_kb.py
```

- **Index:** `kb` (or `SEARCH_INDEX`) on Azure AI Search.
  - Fields: `id` (key = `source_id`), `source_id`, `category` (filterable, facetable), `title`, `content` (analyser `en.microsoft`) and `contentVector`.
- **Hybrid retrieval:**
  - BM25 full-text over `title` and `content`.
  - A **vector** field `contentVector` with **1536 dimensions** (Azure OpenAI **text-embedding-3-small**, embedding `title + content`) and an HNSW profile `kb-hnsw`.
  - The **semantic** configuration **`kb-semantic`** (title field `title`, content field `content`) re-ranks the results.
  - At query time `agents/agentkit/rag.py` sends the keyword query plus a vector query when `EMBED_DEPLOYMENT` is configured. If it is not, retrieval degrades to keyword with semantic ranking, and then to plain keyword.
- **Upload:** `mergeOrUpload`, so re-running the indexer is idempotent.
- **Authentication:** Microsoft Entra ID only. The indexer uses `az account get-access-token` for `https://search.azure.com` and `https://cognitiveservices.azure.com`, and the agents use managed identity through `DefaultAzureCredential`. **No API keys are used.**
- **Telemetry:** every retrieval emits a `rag.retrieve` span (index, k, mode, hits, latency), the metric `sh.rag.latency_ms` and, when nothing is found, `sh.rag.empty`.
