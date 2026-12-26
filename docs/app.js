(() => {
  const TOUR_SHOTS = [
    {
      src: "screenshots/01-popover-limits-dark.png",
      width: 390,
      height: 561,
      layout: "split",
      alt: "Limits Popover in Obsidian Dark Acrylic",
      title: "Limits Popover (Obsidian Dark Acrylic)",
      caption: "Real-time 5h and 7d quota bars with elapsed-time pace ticks, Gemini model shares, and a separate Claude Code local proxy row.",
      highlights: [
        "5h and 7d bars per account with elapsed-time tick",
        "Gemini model share breakdown under the active card",
        "Claude Code local proxy row kept separate from Pro"
      ]
    },
    {
      src: "screenshots/02-popover-usage-light.png",
      width: 390,
      height: 559,
      layout: "split",
      alt: "Usage Popover in Warm Sand Light Acrylic",
      title: "Usage Popover (Warm Sand Light Acrylic)",
      caption: "7-day token spend, smooth trend chart, provider share dots, and top project breakdown with high-contrast dark ink.",
      highlights: [
        "Warm Sand Light Acrylic with WCAG AA dark ink",
        "7-day trend chart with provider share dots",
        "Per-project token totals and estimated API cost"
      ]
    },
    {
      src: "screenshots/03-settings-general-light.png",
      width: 696,
      height: 686,
      layout: "split",
      alt: "Settings General page in Warm Sand Light Acrylic",
      title: "Settings General (Warm Sand Light Acrylic)",
      caption: "Single Window Surface switcher (Acrylic / Mica / Mica Alt / Solid), 5 tint swatches, live 42% transparency slider, and instant search.",
      highlights: [
        "Single dropdown for Acrylic, Mica, Mica Alt, and Solid",
        "Five built-in tint presets plus custom color picker",
        "Live 20%-100% transparency slider with instant preview"
      ]
    },
    {
      src: "screenshots/04-settings-providers-dark.png",
      width: 696,
      height: 686,
      layout: "split",
      alt: "Settings Providers page in Obsidian Dark Acrylic",
      title: "Settings Providers (Obsidian Dark Acrylic)",
      caption: "Per-account AG1 / CL1 / CX1 tabs with live widget preview, readout mode overrides, and Free / Pro / Ultra tier calibration.",
      highlights: [
        "Separate tabs and colors for AG1, CL1, and CX1",
        "Live per-provider widget preview and readout modes",
        "Free, Pro, and Ultra tier budgets per account"
      ]
    },
    {
      src: "screenshots/05-widgets-showcase.png",
      width: 1232,
      height: 572,
      layout: "wide",
      alt: "Dockable widget modes: Taskbar Bar, Side-Edge Notch, and Floating Capsule",
      title: "Dockable Widget Modes",
      caption: "One live widget engine across the Windows 11 taskbar bar, curved right-edge notch, and draggable floating ring capsule.",
      highlights: [
        "Taskbar Bar: fixed-width Obsidian Acrylic readouts",
        "Side-Edge Notch: Warm Sand curved right dock",
        "Floating Capsule: draggable stadium multi-ring HUD"
      ]
    }
  ];

  const GALLERY_SHOTS = [
    {
      src: "screenshots/06-glass-tints-showcase.png",
      width: 1182,
      height: 666,
      alt: "Side-by-side popovers in Midnight Acrylic, Frost Mica 30d Usage, and Emerald Acrylic",
      title: "Glass Tints & Surfaces (Midnight · Frost · Emerald)",
      caption: "Live Windows 11 Acrylic and Mica popovers showing automatic contrast adaptation across dark and light tints, including the 30-day usage chart."
    },
    {
      src: "screenshots/07-settings-widgets-frost.png",
      width: 696,
      height: 686,
      alt: "Settings Widgets page in Frost Light Acrylic",
      title: "Settings · Widgets (Frost Light Acrylic)",
      caption: "One-click switch between Taskbar Bar and Side / Bubble, edge dock selector (Right, Left, Top, Floating), style toggle, and widget opacity slider."
    },
    {
      src: "screenshots/08-settings-alerts-emerald.png",
      width: 696,
      height: 686,
      alt: "Settings Alerts page in Emerald Dark Acrylic",
      title: "Settings · Alerts (Emerald Dark Acrylic)",
      caption: "Selectable quota thresholds (50%, 70%, 80%, 90%, 95%), reset and weekly pacing notifications, and an instant Send test toast button."
    },
    {
      src: "screenshots/09-settings-order-midnight.png",
      width: 696,
      height: 686,
      alt: "Settings Order and Visibility page in Midnight Dark Acrylic",
      title: "Settings · Order & Visibility (Midnight Dark Acrylic)",
      caption: "Reorder provider rows, pick per-account colors, toggle popup and widget visibility, and hide unconfigured tools."
    },
    {
      src: "screenshots/10-connect-hub-obsidian.png",
      width: 446,
      height: 580,
      alt: "1-Click Connect Hub dialog in Obsidian Dark Acrylic",
      title: "1-Click Connect Hub (Obsidian Dark Acrylic)",
      caption: "Browser PKCE OAuth for Claude Pro/Max, auto-detected Antigravity accounts, local CLI discovery, and collapsible manual calibration."
    }
  ];

  const ALL_SHOTS = [...TOUR_SHOTS, ...GALLERY_SHOTS];

  // Sticky scrolled header glass state
  const header = document.getElementById("siteHeader");
  const syncHeader = () => {
    if (header) header.classList.toggle("is-scrolled", window.scrollY > 12);
  };
  window.addEventListener("scroll", syncHeader, { passive: true });
  syncHeader();

  // Mobile nav toggle with Escape support
  const menuToggle = document.getElementById("menuToggle");
  const mobileNav = document.getElementById("mobileNav");
  const closeMenu = () => {
    if (!menuToggle || !mobileNav) return;
    menuToggle.setAttribute("aria-expanded", "false");
    mobileNav.hidden = true;
  };
  if (menuToggle && mobileNav) {
    menuToggle.addEventListener("click", () => {
      const open = menuToggle.getAttribute("aria-expanded") === "true";
      menuToggle.setAttribute("aria-expanded", String(!open));
      mobileNav.hidden = open;
    });
    mobileNav.querySelectorAll("a").forEach((a) => a.addEventListener("click", closeMenu));
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && menuToggle.getAttribute("aria-expanded") === "true") {
        closeMenu();
        menuToggle.focus();
      }
    });
  }

  // Interactive 01-05 tour switcher
  let currentIdx = 0;
  const tabs = Array.from(document.querySelectorAll("#featureTabs .tour-tab"));
  const stageFigure = document.getElementById("stageFigure");
  const stageImg = document.getElementById("stageImg");
  const stageZoomBtn = document.getElementById("stageZoomBtn");
  const stageCounter = document.getElementById("stageCounter");
  const stageTitle = document.getElementById("stageTitle");
  const stageCaption = document.getElementById("stageCaption");
  const stageHighlights = document.getElementById("stageHighlights");

  const pad2 = (n) => String(n).padStart(2, "0");

  const setShot = (idx) => {
    currentIdx = ((idx % TOUR_SHOTS.length) + TOUR_SHOTS.length) % TOUR_SHOTS.length;
    const item = TOUR_SHOTS[currentIdx];
    tabs.forEach((btn, i) => {
      const active = i === currentIdx;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-selected", String(active));
    });
    if (stageFigure) {
      stageFigure.dataset.layout = item.layout || "split";
    }
    if (stageImg) {
      stageImg.style.opacity = "0.25";
      stageImg.src = item.src;
      stageImg.width = item.width;
      stageImg.height = item.height;
      stageImg.alt = item.alt;
      requestAnimationFrame(() => {
        stageImg.style.opacity = "1";
      });
    }
    if (stageZoomBtn) stageZoomBtn.dataset.shotIndex = String(currentIdx);
    if (stageCounter) stageCounter.textContent = `${pad2(currentIdx + 1)} / ${pad2(TOUR_SHOTS.length)}`;
    if (stageTitle) stageTitle.textContent = item.title;
    if (stageCaption) stageCaption.textContent = item.caption;
    if (stageHighlights) {
      stageHighlights.textContent = "";
      (item.highlights || []).forEach((text) => {
        const li = document.createElement("li");
        li.textContent = text;
        stageHighlights.appendChild(li);
      });
    }
  };

  tabs.forEach((btn) => {
    btn.addEventListener("click", () => setShot(Number(btn.dataset.index || 0)));
    btn.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown" || e.key === "ArrowRight") {
        e.preventDefault();
        const next = (currentIdx + 1) % TOUR_SHOTS.length;
        setShot(next);
        tabs[next].focus();
      } else if (e.key === "ArrowUp" || e.key === "ArrowLeft") {
        e.preventDefault();
        const prev = (currentIdx - 1 + TOUR_SHOTS.length) % TOUR_SHOTS.length;
        setShot(prev);
        tabs[prev].focus();
      }
    });
  });

  const prevShot = document.getElementById("prevShot");
  const nextShot = document.getElementById("nextShot");
  if (prevShot) prevShot.addEventListener("click", () => setShot(currentIdx - 1));
  if (nextShot) nextShot.addEventListener("click", () => setShot(currentIdx + 1));

  // Quick Start tabs
  const qsTabs = Array.from(document.querySelectorAll(".qs-tab"));
  const qsPanels = Array.from(document.querySelectorAll(".qs-panel"));
  qsTabs.forEach((tab) => {
    tab.addEventListener("click", () => {
      const target = tab.dataset.qs;
      qsTabs.forEach((t) => {
        const active = t === tab;
        t.classList.toggle("is-active", active);
        t.setAttribute("aria-selected", String(active));
      });
      qsPanels.forEach((panel) => {
        const show = panel.dataset.qsPanel === target;
        panel.classList.toggle("is-active", show);
        panel.hidden = !show;
      });
    });
  });

  // Copy buttons with inline "Copied" state
  document.querySelectorAll(".copy-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const id = btn.dataset.copyTarget;
      const el = id ? document.getElementById(id) : null;
      if (!el) return;
      const text = (el.textContent || "").trim();
      try {
        await navigator.clipboard.writeText(text);
      } catch {
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        document.body.removeChild(ta);
      }
      const orig = btn.textContent;
      btn.textContent = "Copied";
      btn.classList.add("is-copied");
      window.setTimeout(() => {
        btn.textContent = orig;
        btn.classList.remove("is-copied");
      }, 1800);
    });
  });

  // Accessible Screenshot Lightbox across all 10 unique shots (01-10)
  const lightbox = document.getElementById("lightbox");
  const lbImg = document.getElementById("lbImg");
  const lbCaption = document.getElementById("lbCaption");
  const lbCounter = document.getElementById("lbCounter");
  const lbPrev = document.getElementById("lbPrev");
  const lbNext = document.getElementById("lbNext");
  const lbClose = document.getElementById("lbClose");
  const stageZoomCta = document.getElementById("stageZoomCta");
  let lbIdx = 0;
  let lastTrigger = null;

  const renderLightbox = (idx) => {
    lbIdx = ((idx % ALL_SHOTS.length) + ALL_SHOTS.length) % ALL_SHOTS.length;
    const item = ALL_SHOTS[lbIdx];
    if (lbImg) {
      lbImg.src = item.src;
      lbImg.alt = item.alt;
      lbImg.width = item.width;
      lbImg.height = item.height;
    }
    if (lbCounter) lbCounter.textContent = `${pad2(lbIdx + 1)} / ${pad2(ALL_SHOTS.length)}`;
    if (lbCaption) lbCaption.textContent = `${item.title}: ${item.caption}`;
  };

  if (lightbox && typeof lightbox.showModal === "function") {
    const openLightbox = (idx, trigger) => {
      lastTrigger = trigger;
      renderLightbox(idx);
      lightbox.showModal();
    };

    document.querySelectorAll(".shot-trigger").forEach((btn) => {
      btn.addEventListener("click", () => {
        openLightbox(Number(btn.dataset.shotIndex || 0), btn);
      });
    });

    if (stageZoomCta) {
      stageZoomCta.addEventListener("click", () => {
        openLightbox(currentIdx, stageZoomCta);
      });
    }

    const closeLb = () => lightbox.close();
    if (lbClose) lbClose.addEventListener("click", closeLb);
    if (lbPrev) lbPrev.addEventListener("click", () => renderLightbox(lbIdx - 1));
    if (lbNext) lbNext.addEventListener("click", () => renderLightbox(lbIdx + 1));
    lightbox.addEventListener("click", (e) => {
      if (e.target === lightbox) closeLb();
    });
    lightbox.addEventListener("keydown", (e) => {
      if (e.key === "ArrowLeft") renderLightbox(lbIdx - 1);
      if (e.key === "ArrowRight") renderLightbox(lbIdx + 1);
    });
    lightbox.addEventListener("close", () => {
      if (lastTrigger && typeof lastTrigger.focus === "function") lastTrigger.focus();
    });
  }
})();
