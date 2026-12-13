/* Djanki — progressive enhancement.
 *
 * The server renders every page in full. This file adds the things that make
 * writing and browsing feel immediate without becoming a second application:
 * a remembered light/dark theme, a mobile navigation drawer, heading anchors
 * and the margin outline, History API navigation, the editor toolbar and
 * preview, upload drag-and-drop, and removable property rows.
 *
 * Every feature degrades to a working plain page when this file is absent.
 */

(function () {
  "use strict";

  var FRAGMENT_HEADER = "X-Djanki-Fragment";
  var THEME_KEY = "djanki-theme";

  /* ---------------------------------------------------------------------- *
   * Theme
   * ---------------------------------------------------------------------- */

  /** Apply a theme and remember it; the button reflects the current value. */
  function applyTheme(theme, remember) {
    document.documentElement.setAttribute("data-theme", theme);
    document.querySelectorAll("[data-theme-toggle]").forEach(function (button) {
      button.setAttribute("aria-pressed", theme === "dark" ? "true" : "false");
    });
    if (remember) {
      try {
        window.localStorage.setItem(THEME_KEY, theme);
      } catch (error) {
        /* A private window may refuse storage; the theme still applies. */
      }
    }
  }

  /** Wire the header theme button. */
  function initTheme() {
    var buttons = document.querySelectorAll("[data-theme-toggle]");
    if (buttons.length === 0) {
      return;
    }
    var current =
      document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light";
    applyTheme(current, false);

    buttons.forEach(function (button) {
      button.addEventListener("click", function () {
        var next =
          document.documentElement.getAttribute("data-theme") === "dark"
            ? "light"
            : "dark";
        applyTheme(next, true);
      });
    });

    if (window.matchMedia) {
      var query = window.matchMedia("(prefers-color-scheme: dark)");
      var onChange = function (event) {
        var stored = null;
        try {
          stored = window.localStorage.getItem(THEME_KEY);
        } catch (error) {
          stored = null;
        }
        if (!stored) {
          applyTheme(event.matches ? "dark" : "light", false);
        }
      };
      if (query.addEventListener) {
        query.addEventListener("change", onChange);
      }
    }
  }

  /* ---------------------------------------------------------------------- *
   * Disclosures (navigation drawer, account and action menus)
   * ---------------------------------------------------------------------- */

  /** The disclosure elements currently in the document. */
  function openPanels() {
    return document.querySelectorAll(".nav-drawer, .user-menu, .action-menu");
  }

  /** Close a disclosure when the reader clicks elsewhere or presses Escape. */
  function initDisclosures() {
    document.addEventListener("click", function (event) {
      openPanels().forEach(function (panel) {
        if (panel.open && !panel.contains(event.target)) {
          panel.open = false;
        }
      });
      var link = event.target.closest ? event.target.closest(".nav-drawer__panel a") : null;
      if (link) {
        var drawer = link.closest(".nav-drawer");
        if (drawer) {
          drawer.open = false;
        }
      }
    });

    document.addEventListener("keydown", function (event) {
      if (event.key !== "Escape") {
        return;
      }
      openPanels().forEach(function (panel) {
        if (panel.open) {
          panel.open = false;
        }
      });
    });
  }

  /* ---------------------------------------------------------------------- *
   * Search shortcut
   * ---------------------------------------------------------------------- */

  /** Focus the site search with "/" the way documentation sites do. */
  function initSearchShortcut() {
    document.addEventListener("keydown", function (event) {
      if (event.key !== "/" || event.metaKey || event.ctrlKey || event.altKey) {
        return;
      }
      var target = event.target;
      var tag = target && target.tagName ? target.tagName.toLowerCase() : "";
      if (tag === "input" || tag === "textarea" || tag === "select" || target.isContentEditable) {
        return;
      }
      var input = document.getElementById("site-search");
      if (!input) {
        return;
      }
      event.preventDefault();
      input.focus();
      input.select();
    });
  }

  /* ---------------------------------------------------------------------- *
   * Outline
   * ---------------------------------------------------------------------- */

  /** Turn heading text into a stable, URL-safe anchor. */
  function slugify(text) {
    var slug = text
      .normalize("NFC")
      .toLowerCase()
      .replace(/[^\p{L}\p{N}]+/gu, "-")
      .replace(/^-+|-+$/g, "");
    return slug || "section";
  }

  /** Build one outline entry for a heading. */
  function buildItem(heading) {
    var item = document.createElement("li");
    item.className = "outline__item outline__item--" + heading.tagName.toLowerCase();
    var link = document.createElement("a");
    link.className = "outline__link";
    link.href = "#" + heading.id;
    link.textContent = heading.textContent;
    item.appendChild(link);
    return item;
  }

  /** Fill every outline container with the page's current headings. */
  function renderOutlines(headings) {
    document.querySelectorAll("[data-outline-list]").forEach(function (list) {
      list.textContent = "";
      headings.forEach(function (heading) {
        list.appendChild(buildItem(heading));
      });
    });
  }

  /** Mark the link whose section currently occupies the reading position. */
  function trackCurrentSection(headings) {
    if (!("IntersectionObserver" in window)) {
      return;
    }
    var links = new Map();
    document.querySelectorAll(".outline__link").forEach(function (link) {
      links.set(link.getAttribute("href").slice(1), link);
    });
    if (links.size === 0) {
      return;
    }

    var visible = new Set();
    var observer = new IntersectionObserver(
      function (entries) {
        entries.forEach(function (entry) {
          if (entry.isIntersecting) {
            visible.add(entry.target.id);
          } else {
            visible.delete(entry.target.id);
          }
        });

        var currentId = null;
        for (var i = 0; i < headings.length; i += 1) {
          if (visible.has(headings[i].id)) {
            currentId = headings[i].id;
            break;
          }
        }
        if (currentId === null) {
          return;
        }
        links.forEach(function (link, id) {
          if (id === currentId) {
            link.setAttribute("aria-current", "true");
          } else {
            link.removeAttribute("aria-current");
          }
        });
      },
      { rootMargin: "-15% 0px -70% 0px", threshold: 0 }
    );
    headings.forEach(function (heading) {
      observer.observe(heading);
    });
  }

  /** Give headings ids and expose them through the outline containers. */
  function initOutline() {
    var body = document.querySelector("[data-page-body]");
    if (!body) {
      return;
    }

    var headings = Array.prototype.slice
      .call(body.querySelectorAll("h2, h3"))
      .filter(function (heading) {
        return heading.textContent.trim() !== "";
      });

    // Three headings is the point where an outline earns its place.
    if (headings.length < 3) {
      var disclosure = document.querySelector("[data-outline-disclosure]");
      if (disclosure) {
        disclosure.remove();
      }
      return;
    }

    var used = new Map();
    headings.forEach(function (heading) {
      var base = slugify(heading.textContent);
      var count = used.get(base) || 0;
      used.set(base, count + 1);
      heading.id = count === 0 ? base : base + "-" + (count + 1);
    });

    document.querySelectorAll(".doc--outlined").forEach(function (doc) {
      doc.classList.add("doc--has-outline");
    });

    renderOutlines(headings);
    trackCurrentSection(headings);

    var disclosure = document.querySelector("[data-outline-disclosure]");
    if (disclosure) {
      disclosure.hidden = false;
    }
  }

  /* ---------------------------------------------------------------------- *
   * History API navigation
   * ---------------------------------------------------------------------- */

  var inFlight = 0;

  /** Should this click be handled here instead of by the browser? */
  function isEligible(link, event) {
    if (!link || !link.href) {
      return false;
    }
    if (link.target && link.target !== "_self") {
      return false;
    }
    if (link.hasAttribute("download") || link.getAttribute("rel") === "external") {
      return false;
    }
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
      return false;
    }
    if (event.button !== 0) {
      return false;
    }
    var url = new URL(link.href, window.location.href);
    if (url.origin !== window.location.origin) {
      return false;
    }
    if (url.pathname === window.location.pathname && url.search === window.location.search) {
      return false; // same document: an in-page anchor
    }
    return true;
  }

  /** Keep the chrome consistent with the page that was just swapped in. */
  function syncChrome(path) {
    var current = new URL(path, window.location.origin);
    document.querySelectorAll(".site-nav__link").forEach(function (link) {
      var href = new URL(link.href, window.location.href);
      if (href.pathname === current.pathname) {
        link.setAttribute("aria-current", "page");
      } else {
        link.removeAttribute("aria-current");
      }
    });

    var field = document.getElementById("site-search");
    if (field && current.pathname === "/search/") {
      field.value = current.searchParams.get("q") || "";
    }
  }

  /** Replace the content region and announce the change. */
  function swapContent(html, title) {
    var main = document.getElementById("content");
    if (!main) {
      return false;
    }
    main.innerHTML = html;
    document.title = title;

    var heading = main.querySelector("h1");
    var target = heading || main;
    target.setAttribute("tabindex", "-1");
    target.setAttribute("data-focus-target", "");
    target.focus({ preventScroll: true });

    var announcer = document.querySelector("[data-announcer]");
    if (announcer) {
      announcer.textContent = title;
    }
    return true;
  }

  /** Fetch one URL as a fragment and swap it in. */
  function navigate(url, push) {
    if (window.__djankiDirty) {
      var message =
        window.__djankiDirtyMessage ||
        "You have unsaved changes. Leave this page anyway?";
      if (!window.confirm(message)) {
        return;
      }
      window.__djankiDirty = false;
    }

    var token = ++inFlight;
    fetch(url, {
      headers: { "X-Djanki-Fragment": "1" },
      credentials: "same-origin",
      redirect: "follow",
    })
      .then(function (response) {
        if (!response.ok) {
          throw new Error("HTTP " + response.status);
        }
        var contentType = response.headers.get("content-type") || "";
        if (contentType.indexOf("text/html") === -1) {
          throw new Error("not HTML");
        }
        if (new URL(response.url || url).origin !== window.location.origin) {
          throw new Error("cross-origin response");
        }
        return response.text().then(function (html) {
          return { html: html, finalUrl: response.url || url, token: token };
        });
      })
      .then(function (result) {
        if (result.token !== inFlight) {
          return;
        }
        var doc = new DOMParser().parseFromString(result.html, "text/html");
        var fragment = doc.querySelector("[data-fragment]");
        if (!fragment) {
          window.location.assign(url);
          return;
        }
        var titleMeta = doc.querySelector('meta[name="djanki-title"]');
        var title = titleMeta ? titleMeta.getAttribute("content") : doc.title;
        if (!swapContent(fragment.innerHTML, title)) {
          window.location.assign(url);
          return;
        }
        if (push) {
          window.history.pushState({ djanki: true }, "", result.finalUrl);
        }
        syncChrome(result.finalUrl);
        initPage();
        window.scrollTo(0, 0);
      })
      .catch(function () {
        window.location.assign(url);
      });
  }

  function initNavigation() {
    if (!window.fetch || !window.history.pushState || !window.DOMParser) {
      return; // an older browser gets ordinary page loads
    }

    window.history.replaceState({ djanki: true }, "", window.location.href);

    document.addEventListener("click", function (event) {
      var link = event.target.closest ? event.target.closest("a[href]") : null;
      if (!isEligible(link, event)) {
        return;
      }
      event.preventDefault();
      navigate(link.href, true);
    });

    window.addEventListener("popstate", function () {
      navigate(window.location.href, false);
    });
  }

  /* ---------------------------------------------------------------------- *
   * Editor: toolbar, preview, shortcuts and unsaved-change guard
   * ---------------------------------------------------------------------- */

  /** Replace the selection (or insert a placeholder) and keep focus stable. */
  function wrapSelection(textarea, before, after, placeholder) {
    var start = textarea.selectionStart;
    var end = textarea.selectionEnd;
    var selected = textarea.value.slice(start, end);
    var text = selected || placeholder;
    var replacement = before + text + after;
    if (typeof textarea.setRangeText === "function") {
      textarea.setRangeText(replacement, start, end, "end");
    } else {
      textarea.value =
        textarea.value.slice(0, start) + replacement + textarea.value.slice(end);
    }
    if (!selected) {
      var innerStart = start + before.length;
      textarea.setSelectionRange(innerStart, innerStart + placeholder.length);
    }
    textarea.focus();
    textarea.dispatchEvent(new Event("input", { bubbles: true }));
  }

  /** Prefix every selected line (headings, lists and quotes). */
  function prefixLines(textarea, prefix) {
    var start = textarea.selectionStart;
    var end = textarea.selectionEnd;
    var value = textarea.value;
    var lineStart = value.lastIndexOf("\n", start - 1) + 1;
    var lineEnd = value.indexOf("\n", end);
    if (lineEnd === -1) {
      lineEnd = value.length;
    }
    var block = value.slice(lineStart, lineEnd);
    var prefixed = block
      .split("\n")
      .map(function (line) {
        return prefix + line;
      })
      .join("\n");
    if (typeof textarea.setRangeText === "function") {
      textarea.setRangeText(prefixed, lineStart, lineEnd, "end");
    } else {
      textarea.value = value.slice(0, lineStart) + prefixed + value.slice(lineEnd);
    }
    textarea.focus();
    textarea.dispatchEvent(new Event("input", { bubbles: true }));
  }

  /** Apply one toolbar command to the editor textarea. */
  function applyCommand(textarea, command) {
    switch (command) {
      case "bold":
        wrapSelection(textarea, "**", "**", "bold text");
        break;
      case "italic":
        wrapSelection(textarea, "*", "*", "italic text");
        break;
      case "link":
        wrapSelection(textarea, "[", "](https://)", "link text");
        break;
      case "code":
        wrapSelection(textarea, "`", "`", "code");
        break;
      case "heading":
        prefixLines(textarea, "## ");
        break;
      case "list":
        prefixLines(textarea, "- ");
        break;
      case "quote":
        prefixLines(textarea, "> ");
        break;
      default:
        break;
    }
  }

  /** Switch the editor between writing and a server-rendered preview. */
  function showPreview(form, surface, preview, mode) {
    surface.setAttribute("data-mode", mode);
    form.querySelectorAll("[data-editor-mode]").forEach(function (button) {
      button.setAttribute(
        "aria-pressed",
        button.getAttribute("data-editor-mode") === mode ? "true" : "false"
      );
    });
    if (mode !== "preview") {
      return;
    }

    var input = form.querySelector("[data-editor-input]");
    var token = form.querySelector('input[name="csrfmiddlewaretoken"]');
    var url = form.getAttribute("data-preview-url");
    if (!input || !url) {
      return;
    }
    preview.setAttribute("aria-busy", "true");
    preview.innerHTML = "";
    fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/x-www-form-urlencoded",
        "X-CSRFToken": token ? token.value : "",
      },
      body: new URLSearchParams({ main: input.value }),
    })
      .then(function (response) {
        if (!response.ok) {
          throw new Error("HTTP " + response.status);
        }
        return response.json();
      })
      .then(function (data) {
        preview.innerHTML = data.html || "";
      })
      .catch(function () {
        preview.innerHTML = "";
        var notice = document.createElement("p");
        notice.className = "muted";
        notice.textContent =
          preview.getAttribute("data-error") || "The preview could not be loaded.";
        preview.appendChild(notice);
      })
      .then(function () {
        preview.removeAttribute("aria-busy");
      });
  }

  /** Wire one editor form, if present. */
  function initEditor() {
    document.querySelectorAll("[data-editor-form]").forEach(function (form) {
      var input = form.querySelector("[data-editor-input]");
      if (!input) {
        return;
      }
      var surface = form.querySelector(".editor-surface");
      var preview = form.querySelector("[data-editor-preview]");
      var counter = form.querySelector("[data-editor-count]");
      var initial = input.value;
      var dirty = false;

      var updateCount = function () {
        if (counter) {
          counter.textContent = String(input.value.length);
        }
      };
      var updateDirty = function () {
        dirty = input.value !== initial;
        window.__djankiDirty = dirty;
        if (dirty && form.dataset.dirtyMessage) {
          window.__djankiDirtyMessage = form.dataset.dirtyMessage;
        }
      };

      form.querySelectorAll("[data-md]").forEach(function (button) {
        button.addEventListener("click", function () {
          applyCommand(input, button.getAttribute("data-md"));
        });
      });

      form.querySelectorAll("[data-editor-mode]").forEach(function (button) {
        button.addEventListener("click", function () {
          if (surface && preview) {
            showPreview(form, surface, preview, button.getAttribute("data-editor-mode"));
          }
        });
      });

      input.addEventListener("input", function () {
        updateCount();
        updateDirty();
      });

      updateCount();
      updateDirty();

      form.addEventListener("submit", function () {
        window.__djankiDirty = false;
      });

      form.addEventListener("keydown", function (event) {
        if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
          event.preventDefault();
          if (typeof form.requestSubmit === "function") {
            form.requestSubmit();
          } else {
            form.submit();
          }
        }
      });

      window.addEventListener("beforeunload", function (event) {
        if (!dirty || !input.isConnected) {
          return;
        }
        event.preventDefault();
        event.returnValue = "";
      });
    });
  }

  /* ---------------------------------------------------------------------- *
   * Property editor rows
   * ---------------------------------------------------------------------- */

  /** Append one blank category, alias or infobox row to the property editor. */
  function initPropertyRows() {
    document.querySelectorAll("[data-add-property-row]").forEach(function (button) {
      button.addEventListener("click", function () {
        var kind = button.getAttribute("data-add-property-row");
        var container = document.querySelector('[data-property-rows="' + kind + '"]');
        var template = document.querySelector(
          'template[data-property-template="' + kind + '"]'
        );
        if (!container || !template || !template.content.firstElementChild) {
          return;
        }
        var field = kind === "infobox" ? "infobox_key" : kind;
        var index = container.querySelectorAll('[name="' + field + '"]').length;
        var row = template.content.firstElementChild.cloneNode(true);
        row.querySelectorAll('input[type="checkbox"]').forEach(function (box) {
          box.value = String(index);
        });
        container.appendChild(row);
        var input = row.querySelector("input");
        if (input) {
          input.focus();
        }
      });
    });
  }

  /** Turn a row's "Remove" control into a toggle for its hidden checkbox. */
  function initRemoveRows() {
    document.querySelectorAll("[data-remove-row]").forEach(function (button) {
      var initialBox = button.closest(".property-row")
        ? button.closest(".property-row").querySelector('input[type="checkbox"]')
        : null;
      button.setAttribute("aria-pressed", initialBox && initialBox.checked ? "true" : "false");
      button.addEventListener("click", function () {
        var row = button.closest(".property-row");
        if (!row) {
          return;
        }
        var box = row.querySelector('input[type="checkbox"]');
        if (!box) {
          return;
        }
        box.checked = !box.checked;
        row.classList.toggle("is-removed", box.checked);
        button.setAttribute("aria-pressed", box.checked ? "true" : "false");
        var label = box.checked
          ? button.getAttribute("data-undo-label")
          : button.getAttribute("data-remove-label");
        if (label) {
          button.textContent = label;
        }
      });
    });
  }

  /* ---------------------------------------------------------------------- *
   * Upload drop zone
   * ---------------------------------------------------------------------- */

  /** Show the chosen file and accept a drop on the label. */
  function initDropzones() {
    document.querySelectorAll("[data-dropzone]").forEach(function (zone) {
      var input = zone.querySelector('input[type="file"]');
      var label = zone.querySelector("[data-file-name]");
      if (!input) {
        return;
      }

      var show = function () {
        if (label) {
          label.textContent = input.files && input.files.length ? input.files[0].name : "";
        }
      };

      input.addEventListener("change", show);
      ["dragenter", "dragover"].forEach(function (name) {
        zone.addEventListener(name, function (event) {
          event.preventDefault();
          zone.classList.add("is-dragging");
        });
      });
      ["dragleave", "drop"].forEach(function (name) {
        zone.addEventListener(name, function (event) {
          event.preventDefault();
          zone.classList.remove("is-dragging");
        });
      });
      zone.addEventListener("drop", function (event) {
        if (!event.dataTransfer || !event.dataTransfer.files.length) {
          return;
        }
        try {
          input.files = event.dataTransfer.files;
        } catch (error) {
          return;
        }
        show();
        input.dispatchEvent(new Event("change", { bubbles: true }));
      });
    });
  }

  /* ---------------------------------------------------------------------- *
   * Recent changes: live updates
   * ---------------------------------------------------------------------- */

  var RC_POLL_MS = 30000;
  var liveStates = [];
  var liveVisibilityBound = false;

  /** Stop one live poller's interval. */
  function stopLivePolling(state) {
    if (state.timer !== null) {
      window.clearInterval(state.timer);
      state.timer = null;
    }
    state.busy = false;
  }

  /** Show the "new changes" notice above the stream. */
  function showLiveNotice(state, count) {
    if (!state.notice) {
      return;
    }
    state.notice.hidden = false;
    if (state.noticeText) {
      state.noticeText.textContent = state.message + " (" + count + ")";
    }
    if (state.status) {
      state.status.textContent = state.message;
    }
  }

  /** Hide the notice, for example when the reader turns live updates off. */
  function hideLiveNotice(state) {
    if (state.notice) {
      state.notice.hidden = true;
    }
  }

  /** Build the updates URL from the current filters plus the last seen time. */
  function liveUpdatesUrl(state) {
    var url = new URL(state.endpoint, window.location.href);
    var params = new URLSearchParams(window.location.search);
    params.delete("page");
    params.delete("group");
    params.delete("since");
    params.delete("live");
    if (state.since) {
      params.set("since", state.since);
    }
    params.forEach(function (value, key) {
      url.searchParams.set(key, value);
    });
    return url.toString();
  }

  /** Poll once for rows newer than the last seen timestamp. */
  function pollLiveUpdates(state) {
    if (document.hidden || state.busy || !state.root.isConnected) {
      return;
    }
    state.busy = true;
    fetch(liveUpdatesUrl(state), {
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    })
      .then(function (response) {
        if (!response.ok) {
          throw new Error("HTTP " + response.status);
        }
        return response.json();
      })
      .then(function (data) {
        if (data && data.latest) {
          state.since = data.latest;
        }
        var count = data && data.rows ? data.rows.length : 0;
        if (count > 0) {
          showLiveNotice(state, count);
        }
      })
      .catch(function () {
        stopLivePolling(state);
        if (state.status) {
          state.status.textContent = "";
        }
      })
      .then(function () {
        state.busy = false;
      });
  }

  /** Start polling until the tab is hidden or the reader turns it off. */
  function startLivePolling(state) {
    stopLivePolling(state);
    if (document.hidden || !state.root.isConnected) {
      return;
    }
    hideLiveNotice(state);
    pollLiveUpdates(state);
    state.timer = window.setInterval(function () {
      pollLiveUpdates(state);
    }, RC_POLL_MS);
  }

  /** Wire every recent-changes page that offers the live toggle. */
  function initRecentChangesLive() {
    liveStates = liveStates.filter(function (state) {
      return state.root.isConnected;
    });
    document.querySelectorAll("[data-rc-live-root]").forEach(function (root) {
      if (root.getAttribute("data-rc-live-bound") === "1") {
        return;
      }
      var toggle = root.querySelector("[data-rc-live]");
      var endpoint = root.getAttribute("data-rc-updates-url");
      if (!toggle || !endpoint) {
        return;
      }
      root.setAttribute("data-rc-live-bound", "1");
      var state = {
        root: root,
        toggle: toggle,
        endpoint: endpoint,
        since: root.getAttribute("data-rc-since") || "",
        message: root.getAttribute("data-rc-message-new") || "New changes are available.",
        notice: root.querySelector("[data-rc-live-notice]"),
        noticeText: root.querySelector("[data-rc-live-notice-text]"),
        status: root.querySelector("[data-rc-live-status]"),
        timer: null,
        busy: false,
      };
      var refresh = root.querySelector("[data-rc-live-refresh]");
      if (refresh) {
        refresh.addEventListener("click", function () {
          window.location.reload();
        });
      }
      toggle.addEventListener("change", function () {
        if (toggle.checked) {
          startLivePolling(state);
        } else {
          stopLivePolling(state);
          hideLiveNotice(state);
        }
      });
      liveStates.push(state);
      if (toggle.checked) {
        startLivePolling(state);
      }
    });

    if (!liveVisibilityBound) {
      document.addEventListener("visibilitychange", function () {
        liveStates = liveStates.filter(function (state) {
          return state.root.isConnected;
        });
        liveStates.forEach(function (state) {
          if (document.hidden) {
            stopLivePolling(state);
          } else if (state.toggle.checked) {
            startLivePolling(state);
          }
        });
      });
      liveVisibilityBound = true;
    }
  }

  /* ---------------------------------------------------------------------- *
   * Boot
   * ---------------------------------------------------------------------- */

  /** Enhance elements inside the content region; safe to run after a swap. */
  function initPage() {
    initOutline();
    initEditor();
    initPropertyRows();
    initDropzones();
    initRecentChangesLive();
  }

  /** One-time shell features. */
  function init() {
    initTheme();
    initDisclosures();
    initSearchShortcut();
    initRemoveRows();
    initNavigation();
    initPage();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
