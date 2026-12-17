# Workflow diagrams (the five case-study scenarios)

These diagrams show the flows as implemented. Names are real endpoints, events and agents. The architecture overview is in [design-note.md](design-note.md#architecture).

## S1 Booking through the Concierge Agent
```mermaid
sequenceDiagram
  autonumber
  actor P as Patient (web)
  participant GW as API gateway
  participant OR as Orchestrator (LangGraph)
  participant CO as Concierge agent
  participant AP as Appointment svc (MCP)
  participant BUS as Event Grid / PG bus
  participant NO as Notification svc
  P->>GW: POST /api/v1/chat "skin doctor tomorrow morning"
  GW->>OR: JWT checked, x-correlation-id + traceparent
  OR->>OR: input_guard (injection, privacy scope, red flags)
  OR->>CO: A2A task (skill: book)
  CO->>AP: MCP find_slots(department, date)
  CO-->>OR: proposal (2 slots); nothing booked
  OR-->>P: "Shall I book option 1 or 2?" [AI-generated]
  P->>GW: "yes, option 1"
  OR->>CO: A2A confirm
  CO->>AP: MCP book_appointment(idempotency key)
  AP->>BUS: AppointmentBooked (outbox)
  BUS->>NO: consume once (processed_events)
  NO-->>P: confirmation + reminders (24 h, 2 h)
```

## S2 Walk-in visit: consultation, lab test, prescription
```mermaid
sequenceDiagram
  autonumber
  actor R as Reception
  actor D as Doctor
  participant PA as Patient svc
  participant AP as Appointment svc
  participant EMR as EMR svc
  participant TR as Triage agent
  participant LAB as Lab svc
  participant PH as Pharmacy svc
  participant PS as Pharmacy-safety agent
  participant BI as Billing svc
  R->>PA: register / find patient
  R->>AP: walk-in check-in → PatientCheckedIn → OPD queue
  D->>TR: vitals + complaint → urgency + department (red flags rule-based)
  D->>EMR: open encounter, notes, LabOrdered / PrescriptionIssued
  EMR-->>LAB: LabOrdered (event)
  EMR-->>PH: PrescriptionIssued (event)
  PH->>PS: allergy, interaction, dose checks (MCP get_allergies)
  PS-->>PH: warnings → pharmacist verifies (human decision)
  PH-->>BI: MedicationDispensed (event) → charge
  LAB-->>BI: LabResultReady (event) → charge
  EMR-->>BI: EncounterClosed (event) → invoice
```

## S3 Critical lab value escalation
```mermaid
sequenceDiagram
  autonumber
  actor LT as Lab technician
  participant LAB as Lab svc
  participant LR as Lab-results agent
  participant NO as Notification svc
  actor D as Ordering doctor
  participant MON as Azure Monitor
  actor SRE as On-call
  LT->>LAB: result K = 7.1 (critical range)
  LAB-->>LR: CriticalLabValueDetected (event)
  LR->>NO: POST /notifications/staff (doctor, critical_lab_value)
  NO-->>D: page / SMS within 1 min
  LR->>LR: draft patient explanation → approval queue (never auto-sent)
  alt acknowledged < 5 min
    D->>LAB: POST /lab/critical-alerts/{id}/ack
  else not acknowledged
    LAB->>LAB: watchdog marks alert late → log lab.critical_alert_late
    MON-->>SRE: critical-lab-ack-late (Sev1) → runbook RB-4: phone doctor
  end
```

## S4 Admission, discharge and billing (choreographed saga)
```mermaid
sequenceDiagram
  autonumber
  actor D as Doctor
  participant BW as Bed/ward svc
  participant OR as Orchestrator
  participant CD as Clinical-docs agent
  participant EMR as EMR svc
  participant BI as Billing svc
  participant BA as Billing agent (Foundry Agent Service)
  participant NO as Notification svc
  D->>BW: admit (row lock + unique index: one patient per bed) → PatientAdmitted
  BW-->>EMR: PatientAdmitted → IPD encounter
  BW-->>BI: PatientAdmitted → daily bed charges
  D->>OR: POST /flows/discharge
  OR->>CD: draft discharge summary (grounded in EMR, cited)
  OR-->>D: approval card (LangGraph interrupt, expires after 120 min)
  D->>OR: approve / edit / reject
  OR->>EMR: record summary (approved text only)
  OR->>BW: discharge → PatientDischarged (bed released)
  BW-->>BI: PatientDischarged → final charges → InvoiceGenerated
  BI-->>NO: InvoiceGenerated → patient notified
  NO-->>D: (patient) "your bill is ready"
  BI->>BA: explain bill (numbers must match the invoice) · claim pre-check (needs billing approval)
  Note over BW,BI: Compensation: an admission cancelled in error frees the bed and publishes PatientDischarged{cancelled:true}, so billing does not charge the stay
```

## S5 Surge and incident handling
```mermaid
flowchart LR
  A[Morning surge: Locust load + walk-ins] --> B[Dashboard 3: OPD wait and occupancy rise]
  B --> C[Operations agent daily brief:<br/>surge warning citing metrics]
  A --> D[Fault injected: drill D1 / D2]
  D --> E[Azure Monitor log alert fires]
  E --> F[Action group: email + webhook → SRE Alerts page]
  F --> G[On-call follows runbook RB-n]
  G --> H[Service restored; TTD / TTR recorded]
  H --> I[Post-incident review]
```
Measured times to detect and recover are in [incident-drill-report.md](incident-drill-report.md).
