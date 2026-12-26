(() => {
  const SHOTS = [
    {
      src: "screenshots/01-popover-limits-dark.png",
      width: 390,
      height: 561,
      alt: "Limits Popover in Obsidian Dark Acrylic",
      title: "Limits Popover (Obsidian Dark Acrylic)",
      caption: "Real-time 5h and 7d quota bars with elapsed-time pace ticks, Gemini model shares, and a separate Claude Code local proxy row."
    },
    {
      src: "screenshots/02-popover-usage-light.png",
      width: 390,
      height: 559,
      alt: "Usage Popover in Warm Sand Light Acrylic",
      title: "Usage Popover (Warm Sand Light Acrylic)",
      caption: "7-day token spend, smooth trend chart, provider share dots, and top project breakdown with high-contrast dark ink."
    },
    {
      src: "screenshots/03-settings-general-light.png",
      width: 696,
      height: 686,
      alt: "Settings General page in Warm Sand Light Acrylic",
      title: "Settings General (Warm Sand Light Acrylic)",
      caption: "Single Window Surface switcher (Acrylic / Mica / Mica Alt / Solid), 5 tint swatches, live 42% transparency slider, and instant search."
    },
    {
      src: "screenshots/04-settings-providers-dark.png",
      width: 696,
      height: 686,
      alt: "Settings Providers page in Obsidian Dark Acrylic",
      title: "Settings Providers (Obsidian Dark Acrylic)",
      caption: "Per-account AG1 / CL1 / CX1 tabs with live widget preview, readout mode overrides, and Free / Pro / Ultra tier calibration."
    },
    {
      src: "screenshots/05-widgets-showcase.png",
      width: 1076,
      height: 496,
      alt: "Dockable widget modes: Taskbar Bar, Side-Edge Notch, and Floating Capsule",
      title: "Dockable Widget Modes",
      caption: "One live widget engine across the Windows 11 taskbar bar, curved right-edge notch, and draggable floating ring capsule."
    }
  ];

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

  // Interactive 01-05 showcase switcher
  let currentIdx = 0;
  const tabs = Array.from(document.querySelectorAll("#featureTabs .feature-item"));
  const stageImg = document.getElementById("stageImg");
  const stageZoomBtn = document.getElementById("stageZoomBtn");
  const stageCounter = document.getElementById("stageCounter");
  const stageTitle = document.getElementById("stageTitle");
  const stageCaption = document.getElementById("stageCaption");

  const pad2 = (n) => String(n).padStart(2, "0");

  const setShot = (idx) => {
    currentIdx = ((idx % SHOTS.length) + SHOTS.length) % SHOTS.length;
    const item = SHOTS[currentIdx];
    tabs.forEach((btn, i) => {
      const active = i === currentIdx;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-selected", String(active));
    });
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
    if (stageCounter) stageCounter.textContent = `${pad2(currentIdx + 1)} / ${pad2(SHOTS.length)}`;
    if (stageTitle) stageTitle.textContent = item.title;
    if (stageCaption) stageCaption.textContent = item.caption;
  };

  tabs.forEach((btn) => {
    btn.addEventListener("click", () => setShot(Number(btn.dataset.index || 0)));
    btn.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown" || e.key === "ArrowRight") {
        e.preventDefault();
        const next = (currentIdx + 1) % SHOTS.length;
        setShot(next);
        tabs[next].focus();
      } else if (e.key === "ArrowUp" || e.key === "ArrowLeft") {
        e.preventDefault();
        const prev = (currentIdx - 1 + SHOTS.length) % SHOTS.length;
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

  // Accessible Screenshot Lightbox
  const lightbox = document.getElementById("lightbox");
  const lbImg = document.getElementById("lbImg");
  const lbCaption = document.getElementById("lbCaption");
  const lbCounter = document.getElementById("lbCounter");
  const lbPrev = document.getElementById("lbPrev");
  const lbNext = document.getElementById("lbNext");
  const lbClose = document.getElementById("lbClose");
  let lbIdx = 0;
  let lastTrigger = null;

  const renderLightbox = (idx) => {
    lbIdx = ((idx % SHOTS.length) + SHOTS.length) % SHOTS.length;
    const item = SHOTS[lbIdx];
    if (lbImg) {
      lbImg.src = item.src;
      lbImg.alt = item.alt;
      lbImg.width = item.width;
      lbImg.height = item.height;
    }
    if (lbCounter) lbCounter.textContent = `${pad2(lbIdx + 1)} / ${pad2(SHOTS.length)}`;
    if (lbCaption) lbCaption.textContent = `${item.title}: ${item.caption}`;
  };

  if (lightbox && typeof lightbox.showModal === "function") {
    document.querySelectorAll(".shot-trigger").forEach((btn) => {
      btn.addEventListener("click", () => {
        lastTrigger = btn;
        renderLightbox(Number(btn.dataset.shotIndex || 0));
        lightbox.showModal();
      });
    });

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
