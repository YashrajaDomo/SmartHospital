// Apply the saved theme before React renders (no inline script: CSP is script-src 'self').
try { if (localStorage.getItem("sh.theme") === "dark") document.documentElement.classList.add("dark"); } catch { /* storage blocked: stay light */ }

import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import "./index.css";

createRoot(document.getElementById("root")).render(<StrictMode><App /></StrictMode>);
