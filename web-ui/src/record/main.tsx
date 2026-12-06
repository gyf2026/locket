import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "../styles/index.css";
import { RecordApp } from "./RecordApp";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <RecordApp />
  </StrictMode>,
);
