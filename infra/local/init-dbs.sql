-- one database per service (+ "bus" for the local broker and "agents" for orchestrator state)
CREATE DATABASE identity; CREATE DATABASE patient; CREATE DATABASE doctor_staff; CREATE DATABASE appointment;
CREATE DATABASE emr; CREATE DATABASE lab; CREATE DATABASE pharmacy; CREATE DATABASE billing;
CREATE DATABASE bed_ward; CREATE DATABASE notification; CREATE DATABASE agents; CREATE DATABASE bus;
CREATE DATABASE agent_lab_results; CREATE DATABASE agent_pharmacy_safety; CREATE DATABASE agent_operations;
