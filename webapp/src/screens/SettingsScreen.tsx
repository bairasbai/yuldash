// ================================================================
//  Настройки → /settings (RequireAuth). Управление приложением:
//   • Язык РУС/БАШ — переиспользует механизм useLang;
//   • Тема светлая/тёмная/системная — точка правды src/theme.ts;
//   • Размер текста — точка правды src/fontScale.ts (тот же хук, без дублей);
//   • Уведомления / звуки — локальные флаги (src/uiPrefs.ts);
//   • Ссылки: Приватность / Правила / Чёрный список / Согласия / Как оплатить / Пожаловаться;
//   • Удалить аккаунт (POST /me/delete, двойное подтверждение) → чистка сессии → старт;
//   • Выход.
//  Всё двуязычно, токены Canon, safe-area, тач-цели ≥48px.
// ================================================================
import { useLayoutEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useAuth } from "../auth/AuthProvider";
import { useLang } from "../i18n/lang";
import { useTheme, type ThemeMode } from "../theme";
import { useFontScale, type FontScale } from "../fontScale";
import { getUiPref, setUiPref, type UiPrefKey } from "../uiPrefs";
import PushToggle from "../components/PushToggle";
import { deleteAccount } from "../api/auth";
import { ApiError, getSessionGeneration, getToken } from "../api/client";
import {
  bookingCommandOwner, finishDeletedAccountCleanup, pendingDeletedAccountCleanup, type BookingCommandOwner,
  purgeBookingCommands, rememberDeletedAccountCleanup, retryDeletedAccountCleanup,
} from "../utils/bookingCommandStore";
import { reportStorageFailure, storageFenced } from "../utils/storageHealth";
import { SettingsGroup, SettingsNavRow, SettingSwitchRow } from "../components/cabinetUi";
import {
  IconBell,
  IconChevron,
  IconFilter,
  IconGlobe,
  IconInfo,
  IconMap,
  IconShield,
  IconBlock,
  IconFlag,
  IconReceipt,
  IconTextSize,
  IconWallet,
  IconLogout,
  IconTrash,
  IconSettings,
} from "../components/Icons";
import { YuSun, YuMoon } from "../components/BrandIcons";

type DeleteState = "idle" | "confirm" | "deleting" | "deleted";

export default function SettingsScreen() {
  const { appText, lang, setLang } = useLang();
  const { logout, user } = useAuth();
  const navigate = useNavigate();
  const generation = getSessionGeneration();

  const [theme, setThemeMode] = useTheme();
  const [themeSaving, setThemeSaving] = useState(false);
  const [themeSaveError, setThemeSaveError] = useState(false);
  const [scale, setScale] = useFontScale();

  // Локальные тумблеры (уведомления/звуки) — из localStorage.
  const [notifOn, setNotifOn] = useState(() => getUiPref("notifications"));
  const [soundOn, setSoundOn] = useState(() => getUiPref("sounds"));
  const toggle = (key: UiPrefKey, cur: boolean, set: (v: boolean) => void) => {
    const next = !cur;
    setUiPref(key, next);
    set(next);
  };

  const [del, setDel] = useState<DeleteState>("idle");
  const [delError, setDelError] = useState<string | null>(null);
  const [picker, setPicker] = useState<"theme" | "size" | null>(null); // ThemePickerDialog / FontScaleDialog
  const [logoutAsk, setLogoutAsk] = useState(false);
  const [logoutPending, setLogoutPending] = useState(false);
  const [logoutError, setLogoutError] = useState<string | null>(null);
  const busyFor = useRef<string | null>(null);
  const deletionConfirmed = useRef(false);

  useLayoutEffect(() => {
    deletionConfirmed.current = false;
    setDel("idle");
    setDelError(null);
    setLogoutAsk(false);
    setLogoutPending(false);
    setLogoutError(null);
  }, [generation]);

  const saveTheme = async (mode: ThemeMode) => {
    if (themeSaving) return;
    setThemeSaving(true);
    setThemeSaveError(false);
    try {
      await setThemeMode(mode);
      setPicker(open => open === "theme" ? null : open);
    } catch {
      setThemeSaveError(true);
    } finally {
      setThemeSaving(false);
    }
  };

  const themes: { key: ThemeMode; icon: JSX.Element; label: string }[] = [
    { key: "system", icon: <IconSettings size={20} />, label: appText("Как в системе", "Системалағыса") },
    { key: "light", icon: <YuSun size={20} />, label: appText("Светлая", "Яҡты") },
    { key: "dark", icon: <YuMoon size={20} />, label: appText("Тёмная", "Ҡараңғы") },
  ];

  const sizes: { key: FontScale; sample: string; label: string }[] = [
    { key: "normal", sample: "A", label: appText("Обычный", "Ғәҙәти") },
    { key: "large", sample: "A", label: appText("Крупный", "Ҙур") },
    { key: "xlarge", sample: "A", label: appText("Очень крупный", "Бик ҙур") },
  ];

  const links: { key: string; to: string; icon: JSX.Element; title: string; sub: string }[] = [
    {
      key: "blocklist",
      to: "/blocklist",
      icon: <IconBlock size={22} />,
      title: appText("Чёрный список", "Ҡара исемлек"),
      sub: appText("Кого ты заблокировал", "Кемде блокланың"),
    },
    {
      key: "report",
      to: "/report",
      icon: <IconFlag size={22} />,
      title: appText("Пожаловаться", "Зарланырға"),
      sub: appText("На попутчика или поездку", "Юлдашҡа йәки сәфәргә"),
    },
    {
      key: "privacy",
      to: "/privacy",
      icon: <IconShield size={22} />,
      title: appText("Политика конфиденциальности", "Ҡупшылыҡ сәйәсәте"),
      sub: appText("Как мы храним и защищаем данные", "Мәғлүмәтте нисек һаҡлайбыҙ"),
    },
    {
      key: "rules",
      to: "/rules",
      icon: <IconReceipt size={22} />,
      title: appText("Правила сервиса", "Хеҙмәт ҡағиҙәләре"),
      sub: appText("Пользовательское соглашение", "Ҡулланыусы килешеүе"),
    },
    {
      key: "payment-methods",
      to: "/payment-methods",
      icon: <IconWallet size={22} />,
      title: appText("Способы оплаты", "Түләү ысулдары"),
      sub: appText("Выбор для будущих поездок", "Киләһе сәфәрҙәр өсөн һайлау"),
    },
    {
      key: "pricing",
      to: "/pricing",
      icon: <IconWallet size={22} />,
      title: appText("Честно о цене", "Хаҡ тураһында асыҡтан"),
      sub: appText("Попутка, тариф такси и комиссия", "Юлдаш, такси тарифы, комиссия"),
    },
  ];

  async function confirmDelete() {
    if (!user || generation !== getSessionGeneration() || busyFor.current === generation || deletionConfirmed.current) return;
    busyFor.current = generation;
    const owner = bookingCommandOwner(user, generation);
    setDel("deleting");
    setDelError(null);
    try {
      const confirmation = await deleteAccount({ userId: user.id, generation });
      if (confirmation?.ok !== true) throw new Error("Account deletion was not confirmed");
    } catch (e) {
      if (busyFor.current === generation) busyFor.current = null;
      if (generation !== getSessionGeneration()) return;
      const notReady = e instanceof ApiError && (e.status === 404 || e.status === 405);
      // 409 — сервер объяснил, что закрыть до удаления и когда можно (комиссия, живая поездка, отмена в
      // пути — решение 24.10.2026). Его текст уже на языке человека; «проверь связь» тут неправда.
      const explained = e instanceof ApiError && e.status === 409 && e.message ? e.message : "";
      setDelError(
        explained ||
        (notReady
          ? appText(
              "Удаление аккаунта скоро заработает. Пока напиши нам в поддержку — удалим вручную.",
              "Аккаунт бөтөрөү тиҙҙән эшләй. Хәҙергә ярҙамға яҙ — ҡулдан бөтөрәбеҙ."
            )
          : appText(
              "Не получилось удалить аккаунт. Проверь связь и попробуй ещё раз.",
              "Аккаунтты бөтөрөп булманы. Бәйләнеште тикшереп, ҡабат ҡара."
            ))
      );
      setDel("confirm");
      return;
    }

    // Подтверждённый сервером результат не превращаем в отказ из-за локальной уборки.
    if (generation === getSessionGeneration()) {
      deletionConfirmed.current = true;
      setDel("deleted");
    }
    if (owner) await rememberDeletedAccountCleanup(owner);
    const stillOnDeletedAccount = generation === getSessionGeneration();
    let logoutFailed = false;
    try {
      if (stillOnDeletedAccount) await logout();
    } catch {
      logoutFailed = true;
    }
    const loggedOutGeneration = getSessionGeneration();
    let purgeFailed = false;
    try {
      if (owner) {
        if (loggedOutGeneration === generation || storageFenced()) await purgeBookingCommands(owner);
        else await finishDeletedAccountCleanup(owner);
      }
    } catch {
      purgeFailed = true;
    } finally {
      if (busyFor.current === generation) busyFor.current = null;
    }
    const mayAffectScreen = stillOnDeletedAccount && loggedOutGeneration === getSessionGeneration()
      && (generation === loggedOutGeneration || !getToken());
    if (!mayAffectScreen) return;
    if (logoutFailed || purgeFailed || getToken()) {
      setDelError(appText(
        "Аккаунт удалён на сервере. Не удалось завершить очистку на этом устройстве. Попробуй выйти из аккаунта.",
        "Аккаунт серверҙа бөтөрөлдө. Был ҡоролмала таҙартыуҙы тамамлап булманы. Аккаунттан сығып ҡара.",
      ));
      if (purgeFailed && !getToken()) reportStorageFailure();
      return;
    }
    navigate("/splash", { replace: true });
  }

  async function confirmLogout() {
    if (generation !== getSessionGeneration() || busyFor.current === generation) return;
    busyFor.current = generation;
    setLogoutPending(true);
    setLogoutError(null);
    let pendingCleanup: BookingCommandOwner | undefined;
    try {
      pendingCleanup = (await pendingDeletedAccountCleanup()).find(owner => owner.generation === generation);
      if (generation !== getSessionGeneration()) return;
      await logout();
      if (generation === getSessionGeneration()) {
        if (getToken()) throw new Error("Local logout was not confirmed");
        setLogoutAsk(false);
      }
    } catch {
      if (generation === getSessionGeneration()) setLogoutError(appText(
        "Не получилось выйти. Попробуй ещё раз.", "Сығып булманы. Ҡабатлап ҡара.",
      ));
    } finally {
      const afterLogout = getSessionGeneration();
      if (pendingCleanup && afterLogout !== generation && !storageFenced()) {
        try {
          await finishDeletedAccountCleanup(pendingCleanup);
        } catch {
          if (afterLogout === getSessionGeneration() && !getToken()) reportStorageFailure();
        }
      }
      if (afterLogout !== generation && !storageFenced()) void retryDeletedAccountCleanup();
      if (busyFor.current === generation) busyFor.current = null;
      if (generation === getSessionGeneration()) setLogoutPending(false);
    }
  }

  const themeLabel = themes.find((t) => t.key === theme)?.label ?? "";
  const sizeLabel = sizes.find((x) => x.key === scale)?.label ?? "";
  const version = import.meta.env.VITE_APP_VERSION ?? "web";

  return (
    <div className="cabinet settings">
      {/* Заголовок как в приложении: 34/40 Bold CanonGreen + подпись 16 muted; без верхней панели. */}
      <div className="settings__title">
        <h1>{appText("Настройки", "Көйләүҙәр")}</h1>
        <p>{appText("Настрой приложение под себя", "Ҡушымтаны үҙеңә көйлә")}</p>
      </div>

      <SettingsGroup>
        <SettingSwitchRow
          icon={<IconBell size={24} />}
          title={appText("Уведомления", "Хәбәрҙәр")}
          subtitle={appText("Получать важные обновления и напоминания", "Мөһим иҫкәртеүҙәр алыу")}
          checked={notifOn}
          onChange={() => toggle("notifications", notifOn, setNotifOn)}
        />
        <SettingsNavRow
          icon={<IconGlobe size={24} />}
          title={appText("Язык", "Тел")}
          subtitle={lang === "ba" ? "Башҡортса" : "Русский"}
          onClick={() => void setLang(lang === "ba" ? "ru" : "ba")}
        />
        <SettingsNavRow
          icon={<IconMap size={24} />}
          title={appText("Тема", "Тема")}
          subtitle={themeLabel}
          onClick={() => {
            setThemeSaveError(false);
            setPicker(picker === "theme" ? null : "theme");
          }}
        />
        {picker === "theme" && (
          <div className="settings-group__body">
            {themeSaving && <p role="status">{appText("Сохраняем тему…", "Теманы һаҡлайбыҙ…")}</p>}
            {themeSaveError && <p role="alert">{appText("Не получилось сохранить тему. Попробуй ещё раз.", "Теманы һаҡлап булманы. Ҡабатлап ҡара.")}</p>}
            <div className="seg">
              {themes.map((th) => (
                <button
                  key={th.key}
                  type="button"
                  className={"seg__item" + (theme === th.key ? " is-active" : "")}
                  onClick={() => void saveTheme(th.key)}
                  disabled={themeSaving}
                  aria-pressed={theme === th.key}
                >
                  <span aria-hidden>{th.icon}</span>
                  {th.label}
                </button>
              ))}
            </div>
          </div>
        )}
        <SettingsNavRow
          icon={<IconTextSize size={24} />}
          title={appText("Размер текста", "Текст ҙурлығы")}
          subtitle={sizeLabel}
          onClick={() => setPicker(picker === "size" ? null : "size")}
        />
        {picker === "size" && (
          <div className="settings-group__body">
            <p className="dl-hint">{appText("Увеличь текст во всём приложении — так удобнее читать.", "Бөтә ҡушымтала текстты ҙурайт — уҡырға уңайлыраҡ.")}</p>
            <div className="seg fontscale__seg">
              {sizes.map((x) => (
                <button
                  key={x.key}
                  type="button"
                  className={"seg__item" + (scale === x.key ? " is-active" : "")}
                  onClick={() => { setScale(x.key); setPicker(null); }}
                  aria-pressed={scale === x.key}
                >
                  <span className={"fontscale__a fontscale__a--" + x.key} aria-hidden>{x.sample}</span>
                  {x.label}
                </button>
              ))}
            </div>
          </div>
        )}
      </SettingsGroup>

      {/* Web Push — честная подписка с мягкой деградацией (см. PushToggle) */}
      <PushToggle />

      <SettingsGroup>
        <SettingsNavRow
          icon={<IconShield size={24} />}
          title={appText("Приватность", "Махсуслыҡ")}
          subtitle={appText("Управление безопасностью и данными", "Хәүефһеҙлек һәм мәғлүмәт")}
          onClick={() => navigate("/my-data")}
        />
        <SettingsNavRow
          icon={<IconReceipt size={24} />}
          title={appText("Согласия и данные", "Ризалыҡтар һәм мәғлүмәт")}
          subtitle={appText("Оферта, политика, геолокация — 152-ФЗ", "Оферта, сәйәсәт, геолокация — 152-ФЗ")}
          onClick={() => navigate("/consents")}
        />
        <SettingSwitchRow
          icon={<IconBell size={24} />}
          title={appText("Звуки", "Тауыштар")}
          subtitle={appText("Звуковые уведомления и эффекты", "Тауышлы хәбәрҙәр")}
          checked={soundOn}
          onChange={() => toggle("sounds", soundOn, setSoundOn)}
        />
      </SettingsGroup>

      <SettingsGroup>
        <SettingsNavRow
          icon={<IconFilter size={24} />}
          title={appText("Фильтры по умолчанию", "Ғәҙәти фильтрҙар")}
          subtitle={appText("Условия поиска поездок", "Сәфәр эҙләү шарттары")}
          onClick={() => navigate("/filters")}
        />
        <SettingsNavRow
          icon={<IconWallet size={24} />}
          title={appText("Оплата поездок", "Сәфәр түләүе")}
          subtitle={appText("Как оплачивать поездки в Юлдаш", "Юлдашта сәфәр өсөн нисек түләргә")}
          onClick={() => navigate("/payment-info")}
        />
      </SettingsGroup>

      {/* Кабинет админа — только для role == "admin" */}
      {user?.role === "admin" && (
        <SettingsGroup>
          <SettingsNavRow
            icon={<IconShield size={24} />}
            title={appText("Кабинет админа", "Админ кабинеты")}
            subtitle={appText("Заявки, отклики, реклама — единый центр", "Заявкалар, яуаптар, реклама — берҙәм үҙәк")}
            onClick={() => navigate("/admin")}
          />
        </SettingsGroup>
      )}

      {/* Есть только в вебе: правила, жалоба, чёрный список, способы и честность оплаты. */}
      <SettingsGroup>
        {links.map((r) => (
          <SettingsNavRow key={r.key} icon={r.icon} title={r.title} subtitle={r.sub} onClick={() => navigate(r.to)} />
        ))}
      </SettingsGroup>

      <SettingsGroup>
        <SettingsNavRow
          icon={<IconInfo size={24} />}
          title={appText("О приложении", "Ҡушымта тураһында")}
          subtitle={appText(`Версия ${version}`, `Нөсхә ${version}`)}
        />
      </SettingsGroup>

      <SettingsGroup>
        <SettingsNavRow
          icon={<IconLogout size={24} />}
          title={appText("Выйти из аккаунта", "Иҫәптән сығыу")}
          subtitle={appText("Завершить сеанс на этом устройстве", "Был ҡоролмала сеансты тамамлау")}
          onClick={() => { if (generation === getSessionGeneration() && !logoutPending && del !== "deleting") { setLogoutError(null); setLogoutAsk((v) => !v); } }}
        />
        {logoutAsk && (
          <div className="settings-group__body settings-confirm">
            <strong>{appText("Выйти из аккаунта?", "Иҫәптән сығаһыңмы?")}</strong>
            <span>{appText("Чтобы вернуться, нужно будет снова войти.", "Кире ҡайтыу өсөн яңынан инергә кәрәк буласаҡ.")}</span>
            <div className="settings-confirm__row">
              <button type="button" className="btn-ghost settings-confirm__danger" onClick={() => void confirmLogout()} disabled={logoutPending || del === "deleting"}>
                {logoutPending ? appText("Выходим…", "Сығабыҙ…") : appText("Выйти", "Сығыу")}
              </button>
              <button type="button" className="btn-ghost settings-confirm__muted" onClick={() => { if (generation === getSessionGeneration()) setLogoutAsk(false); }} disabled={logoutPending}>
                {appText("Отмена", "Баш тартыу")}
              </button>
            </div>
            {logoutError && <p role="alert">{logoutError}</p>}
          </div>
        )}
      </SettingsGroup>

      {/* Удалить аккаунт — DangerActionCard: красная рамка, красная плитка с корзиной. */}
      <button type="button" className="danger-card" onClick={() => { if (generation === getSessionGeneration()) setDel(del === "idle" ? "confirm" : "idle"); }} disabled={del === "deleting" || del === "deleted" || logoutPending}>
        <span className="danger-card__icon" aria-hidden><IconTrash size={24} /></span>
        <span className="danger-card__text">
          <strong>{appText("Удалить аккаунт", "Аккаунтты бөтөрөргә")}</strong>
          <small>
            {appText(
              "Профиль, поездки и чаты удалятся без возврата.",
              "Профиль, сәфәрҙәр һәм чаттар кире ҡайтарылмайынса юйыла."
            )}
          </small>
        </span>
        <span className="settings-row__chev" aria-hidden><IconChevron size={20} /></span>
      </button>
      {del === "deleted" && (
        <div className="settings-confirm settings-confirm--card">
          <strong>{appText("Аккаунт удалён на сервере", "Аккаунт серверҙа бөтөрөлдө")}</strong>
          {delError && <div className="auth__error" role="alert">{delError}</div>}
        </div>
      )}
      {del !== "idle" && del !== "deleted" && (
        <div className="settings-confirm settings-confirm--card">
          <strong>{appText("Точно удалить? Это навсегда.", "Ысынлап бөтөрәбеҙме? Был мәңгегә.")}</strong>
          {delError && <div className="auth__error" role="alert">{delError}</div>}
          <div className="settings-confirm__row">
            <button type="button" className="btn-soft" onClick={() => { setDel("idle"); setDelError(null); }} disabled={del === "deleting"}>
              {appText("Оставить", "Ҡалдырырға")}
            </button>
            <button type="button" className="btn-danger" onClick={() => void confirmDelete()} disabled={del === "deleting"}>
              {del === "deleting" ? appText("Удаляем…", "Бөтөрәбеҙ…") : appText("Да, удалить навсегда", "Эйе, мәңгегә бөтөр")}
            </button>
          </div>
        </div>
      )}

      <p className="settings__copy">Юлдаш © 2026</p>
    </div>
  );
}
