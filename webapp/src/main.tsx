import StorageBoundary from "./components/StorageBoundary";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import App from "./App";
import TaxiGuestScreen from "./screens/TaxiGuestScreen";
import { LangProvider } from "./i18n/lang";
import { restoreLanguage } from "./i18n/languagePreference";
import { AuthProvider } from "./auth/AuthProvider";
import { OwnBookingsProvider } from "./booking/OwnBookingsProvider";
import { applyFontScale } from "./fontScale";
import { restoreTheme } from "./theme";
import "./index.css";
import "./ui.css";

// Тема и крупный шрифт — применяем ДО первого кадра, чтобы не мигало.
function AppBootstrap() {
  applyFontScale();
  return (

// Service worker регистрирует UpdateBanner: ему же нужен колбэк «есть новая
// версия», а две регистрации подряд — лишний повод для гонки.

  <StrictMode>
    <BrowserRouter>
      <AuthProvider>
        <LangProvider>
          <OwnBookingsProvider>
            <App />
          </OwnBookingsProvider>
        </LangProvider>
      </AuthProvider>
    </BrowserRouter>
  </StrictMode>
  );
}

void Promise.all([restoreTheme(), restoreLanguage()]).then(() => {
  const root = createRoot(document.getElementById("root")!);
  if (window.location.pathname === "/taxi-guest") {
    applyFontScale();
    root.render(<StrictMode><TaxiGuestScreen /></StrictMode>);
    return;
  }
  root.render(<StorageBoundary><AppBootstrap /></StorageBoundary>);
});
