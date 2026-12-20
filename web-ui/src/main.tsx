import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { loadEnDict } from "./i18n";
import { bootstrapTokenFromHash } from "./lib/api";
import { detectLang } from "./lib/lang";
import "./styles/index.css";

bootstrapTokenFromHash();

const mount = () => {
  createRoot(document.getElementById("root")!).render(
    <StrictMode>
      <App />
    </StrictMode>,
  );
};

if (detectLang() === "en") {
  void loadEnDict().finally(mount);
} else {
  mount();
}
