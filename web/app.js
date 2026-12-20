const authScreen = document.querySelector("#auth-screen");
const app = document.querySelector("#app");
const authForm = document.querySelector("#auth-form");
let authMode = "login";
let currentUser = null;
let allBooks = [];
let currentPage = 1;
let analyticsCharts = [];
let digitalView = "catalog";
let digitalCategoriesLoaded = false;
let digitalSearchTimer;
const initialChatMarkup = document.querySelector("#chatbot-messages").innerHTML;

function resetChatbot() {
  document.querySelector("#chatbot-messages").innerHTML = initialChatMarkup;
  document.querySelector("#chatbot-panel").hidden = true;
  document.querySelector("#chatbot-toggle").setAttribute("aria-expanded", "false");
}

function csrfToken() {
  const entry = document.cookie.split("; ").find(item => item.startsWith("library_csrf="));
  return entry ? decodeURIComponent(entry.slice("library_csrf=".length)) : "";
}

async function api(path, options = {}) {
  const headers = new Headers(options.headers || {});
  if (!["GET", "HEAD", "OPTIONS"].includes((options.method || "GET").toUpperCase())) {
    const token = csrfToken();
    if (token) headers.set("X-CSRF-Token", token);
  }
  const response = await fetch(path, {...options, headers});
  const data = response.status === 204 ? null : await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || "Something went wrong");
  return data;
}

function notify(message) {
  const toast = document.querySelector("#toast");
  toast.textContent = message;
  toast.classList.add("show");
  setTimeout(() => toast.classList.remove("show"), 2600);
}

function escapeHtml(value) {
  const node = document.createElement("span");
  node.textContent = value ?? "";
  return node.innerHTML;
}

function setAuthMode(mode) {
  authMode = mode;
  const register = mode === "register";
  document.querySelector("#auth-eyebrow").textContent = register ? "JOIN THE COMMUNITY" : "WELCOME BACK";
  document.querySelector("#auth-title").textContent = register ? "Create your account" : "Sign in to your library";
  document.querySelector("#auth-subtitle").textContent = register ? "Start exploring and borrowing from the collection." : "Access your collection and borrowing activity.";
  document.querySelector(".name-field").hidden = !register;
  document.querySelector(".confirm-field").hidden = !register;
  authForm.elements.password.minLength = register ? 12 : 1;
  authForm.elements.password.autocomplete = register ? "new-password" : "current-password";
  document.querySelector(".auth-options").hidden = register;
  document.querySelector(".auth-submit").textContent = register ? "Create account" : "Sign in";
  document.querySelector(".auth-switch").innerHTML = register
    ? 'Already have an account? <button id="switch-auth" type="button">Sign in</button>'
    : 'New to the library? <button id="switch-auth" type="button">Create an account</button>';
  document.querySelector("#switch-auth").addEventListener("click", () => setAuthMode(register ? "login" : "register"));
  authForm.reset();
}

document.querySelector("#switch-auth").addEventListener("click", () => setAuthMode("register"));
const resetDialog = document.querySelector("#password-reset-modal");
const resetRequestForm = document.querySelector("#password-reset-request-form");
const resetCompleteForm = document.querySelector("#password-reset-complete-form");
let passwordResetToken = "";

function openPasswordReset(token = "") {
  passwordResetToken = token;
  resetRequestForm.hidden = Boolean(token);
  resetCompleteForm.hidden = !token;
  if (!token) resetRequestForm.elements.email.value = authForm.elements.email.value;
  resetDialog.showModal();
}

document.querySelector("#forgot").addEventListener("click", () => openPasswordReset());
document.querySelector("#password-reset-close").addEventListener("click", () => resetDialog.close());
resetRequestForm.addEventListener("submit", async event => {
  event.preventDefault();
  try {
    const result = await api("/api/auth/password-reset/request", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({email: resetRequestForm.elements.email.value})
    });
    notify(result.message);
    resetDialog.close();
  } catch (error) {
    notify(error.message);
  }
});
resetCompleteForm.addEventListener("submit", async event => {
  event.preventDefault();
  const data = Object.fromEntries(new FormData(resetCompleteForm));
  try {
    const result = await api("/api/auth/password-reset/confirm", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({...data, token: passwordResetToken})
    });
    passwordResetToken = "";
    window.history.replaceState(null, "", window.location.pathname + window.location.search);
    await api("/api/auth/logout", {method: "POST"});
    resetDialog.close();
    currentUser = null;
    app.hidden = true;
    authScreen.hidden = false;
    resetChatbot();
    setAuthMode("login");
    notify(result.message);
  } catch (error) {
    notify(error.message);
  }
});
const resetTokenFromUrl = new URLSearchParams(window.location.hash.slice(1)).get("reset_token");
if (resetTokenFromUrl) openPasswordReset(resetTokenFromUrl);
document.querySelector(".password-toggle").addEventListener("click", event => {
  const input = authForm.elements.password;
  input.type = input.type === "password" ? "text" : "password";
  event.currentTarget.textContent = input.type === "password" ? "Show" : "Hide";
});

authForm.addEventListener("submit", async event => {
  event.preventDefault();
  const data = Object.fromEntries(new FormData(authForm));
  try {
    if (authMode === "register") {
      await api("/api/auth/register", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({
          full_name: data.full_name,
          email: data.email,
          password: data.password,
          confirm_password: data.confirm_password
        })
      });
      notify("Account created. Please sign in.");
      setAuthMode("login");
    } else {
      const result = await api("/api/auth/login", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({email: data.email, password: data.password, remember: Boolean(data.remember)})
      });
      resetChatbot();
      currentUser = result.user;
      await showApp();
    }
  } catch (error) {
    notify(error.message);
  }
});

async function showApp() {
  authScreen.hidden = true;
  app.hidden = false;
  document.querySelector("#profile-name").textContent = currentUser.full_name;
  document.querySelector("#profile-role").textContent = currentUser.role === "admin" ? "Administrator" : "Member";
  document.querySelector("#profile-avatar").textContent =
    currentUser.full_name.split(" ").map(word => word[0]).join("").slice(0, 2).toUpperCase();
  document.querySelector("#welcome-title").textContent = `Welcome back, ${currentUser.full_name.split(" ")[0]}`;
  document.querySelectorAll(".admin-only").forEach(element => element.hidden = currentUser.role !== "admin");
  document.querySelectorAll(".student-only").forEach(element => element.hidden = currentUser.role !== "student");
  await Promise.all([loadLibrary(), loadDashboard(), loadNotifications()]);
}

async function restoreSession() {
  try {
    currentUser = await api("/api/auth/me");
    await showApp();
  } catch {
    authScreen.hidden = false;
  }
}

function coverUrl(book) {
  return book.cover_url || "data:image/svg+xml;charset=UTF-8," + encodeURIComponent(`
    <svg xmlns="http://www.w3.org/2000/svg" width="400" height="600">
      <rect width="400" height="600" fill="#e6e0cf"/>
      <rect x="24" y="24" width="352" height="552" rx="8" fill="#174d35"/>
      <text x="200" y="280" fill="#f7f2df" font-family="Georgia" font-size="30" text-anchor="middle">${escapeHtml(book.title)}</text>
    </svg>`);
}

function bookCard(book) {
  const admin = currentUser?.role === "admin";
  const available = book.available_copies > 0;
  return `
    <article class="book-card">
      <div class="cover-wrap">
        <img src="${escapeHtml(coverUrl(book))}" alt="${escapeHtml(book.title)} cover" loading="lazy">
        <span class="availability ${available ? "available" : "issued"}">${available ? `${book.available_copies} available` : "Issued"}</span>
      </div>
      <div class="book-info">
        <p>${escapeHtml(book.category)}</p>
        <h3>${escapeHtml(book.title)}</h3>
        <span>${escapeHtml(book.author)} · ${escapeHtml(book.publication_year || "Year unknown")}</span>
        <div class="card-actions">
          <button class="detail-button" data-detail="${escapeHtml(book.book_id)}">View details</button>
          ${admin
            ? `<button class="icon-action" data-edit="${escapeHtml(book.book_id)}">Edit</button><button class="icon-action" data-codes="${escapeHtml(book.book_id)}">QR & Barcode</button><button class="icon-action danger" data-delete="${escapeHtml(book.book_id)}">Delete</button>`
            : available
              ? `<button class="icon-action borrow" data-borrow="${escapeHtml(book.book_id)}">Borrow</button>`
              : `<button class="icon-action" data-reserve="${escapeHtml(book.book_id)}">Reserve</button>`}
        </div>
      </div>
    </article>`;
}

function renderStats(items) {
  document.querySelector("#stats").innerHTML = items.map(([label, value, icon]) => `
    <article class="stat-card"><div class="stat-icon">${icon}</div><div><strong>${value}</strong><span>${label}</span></div></article>
  `).join("");
}

async function loadDashboard() {
  if (currentUser.role !== "admin") {
    const loans = await api("/api/loans");
    const recommendations = await api("/api/recommendations/personalized?limit=8");
    const trending = await api("/api/recommendations/trending?limit=8");
    const preferences = await api("/api/preferences");
    const categoryData = await api("/api/books?limit=100&page=1");
    const active = loans.filter(loan => loan.request_status === "approved" && loan.return_status !== "approved").length;
    const overdue = loans.filter(loan => loan.overdue).length;
    renderStats([
      ["Books", allBooks.length, "▦"],
      ["Available", allBooks.filter(book => book.available_copies > 0).length, "✓"],
      ["My borrowed", active, "◷"],
      ["Overdue", overdue, "!"]
    ]);
    document.querySelector("#preference-panel").hidden = false;
    document.querySelector("#recommendation-sections").hidden = false;
    const categories = [...new Set(categoryData.items.map(book => book.category).filter(Boolean))].sort();
    document.querySelector("#preference-options").innerHTML = categories.map(category => `
      <label><input type="checkbox" value="${escapeHtml(category)}"
        ${preferences.favorite_categories.includes(category) ? "checked" : ""}> ${escapeHtml(category)}</label>
    `).join("");
    document.querySelector("#recommended-grid").innerHTML = recommendations.items.length
      ? recommendations.items.map(bookCard).join("")
      : '<div class="empty-state">Borrow or review books to personalize this section.</div>';
    document.querySelector("#trending-grid").innerHTML = trending.items.length
      ? trending.items.map(bookCard).join("")
      : '<div class="empty-state">No trending books yet.</div>';
    document.querySelector("#recent-grid").innerHTML = allBooks.slice(0, 8).map(bookCard).join("");
    return;
  }
  const data = await api("/api/dashboard");
  renderStats([
    ["Total books", data.total_books, "▦"],
    ["Available copies", data.available_books, "✓"],
    ["Issued books", data.issued_books, "◷"],
    ["Overdue", data.overdue_books, "!"],
    ["Members", data.total_users, "♙"],
    ["Pending borrow", data.pending_borrow_requests, "＋"],
    ["Pending return", data.pending_return_requests, "↩"]
  ]);
  document.querySelector("#recent-grid").innerHTML = data.recent.map(bookCard).join("");
  document.querySelector("#stats").style.gridTemplateColumns = "repeat(4, 1fr)";
}

function initializeAnalyticsDates() {
  const end = new Date();
  const start = new Date(end.getFullYear(), end.getMonth() - 11, 1);
  const toInputDate = value => {
    const localDate = new Date(value.getTime() - value.getTimezoneOffset() * 60000);
    return localDate.toISOString().slice(0, 10);
  };
  document.querySelector("#analytics-start").value ||= toInputDate(start);
  document.querySelector("#analytics-end").value ||= toInputDate(end);
}

function renderAnalyticsTable(id, rows, columns, emptyMessage) {
  const target = document.querySelector(id);
  target.innerHTML = rows.length
    ? rows.map(row => `<tr>${columns.map(column => `<td>${column(row)}</td>`).join("")}</tr>`).join("")
    : `<tr><td class="empty-table" colspan="${columns.length}">${emptyMessage}</td></tr>`;
}

function renderAnalyticsCharts(report) {
  analyticsCharts.forEach(chart => chart.destroy());
  analyticsCharts = [];
  if (!window.Chart) {
    throw new Error("Charts could not load. Check your connection and refresh the report.");
  }
  const months = report.monthly_statistics;
  const categoryRows = report.category_statistics;
  analyticsCharts.push(new Chart(document.querySelector("#monthly-chart"), {
    type: "line",
    data: {
      labels: months.map(row => row.month),
      datasets: [
        {label: "Borrowed", data: months.map(row => row.borrowed), borderColor: "#174b35",
          backgroundColor: "rgba(23,75,53,.12)", tension: .3, fill: true},
        {label: "Returned", data: months.map(row => row.returned), borderColor: "#c5a96c",
          backgroundColor: "rgba(197,169,108,.12)", tension: .3, fill: true}
      ]
    },
    options: {responsive: true, maintainAspectRatio: false, interaction: {mode: "index", intersect: false},
      plugins: {tooltip: {enabled: true}}, scales: {y: {beginAtZero: true, ticks: {precision: 0}}}}
  }));
  analyticsCharts.push(new Chart(document.querySelector("#fine-chart"), {
    type: "bar",
    data: {
      labels: months.map(row => row.month),
      datasets: [{label: "Fines collected (R)", data: months.map(row => row.fine_total),
        backgroundColor: "#c5a96c", borderRadius: 5}]
    },
    options: {responsive: true, maintainAspectRatio: false, plugins: {tooltip: {enabled: true}},
      scales: {y: {beginAtZero: true}}}
  }));
  analyticsCharts.push(new Chart(document.querySelector("#category-chart"), {
    type: "bar",
    data: {
      labels: categoryRows.map(row => row.category),
      datasets: [{label: "Titles", data: categoryRows.map(row => row.book_count),
        backgroundColor: "#174b35", borderRadius: 4}]
    },
    options: {indexAxis: "y", responsive: true, maintainAspectRatio: false,
      plugins: {tooltip: {enabled: true}}, scales: {x: {beginAtZero: true, ticks: {precision: 0}}}}
  }));
}

async function loadAnalytics() {
  initializeAnalyticsDates();
  const start = document.querySelector("#analytics-start").value;
  const end = document.querySelector("#analytics-end").value;
  if (!start || !end || start > end) {
    notify("Choose a valid date range");
    return;
  }
  try {
    const params = new URLSearchParams({start_date: start, end_date: end});
    const report = await api(`/api/admin/analytics?${params}`);
    const stats = report.summary;
    document.querySelector("#analytics-stats").innerHTML = [
      ["Total books", stats.total_books, "▦"],
      ["Available books", stats.available_books, "✓"],
      ["Issued now", stats.issued_books, "◷"],
      ["Registered students", stats.registered_students, "♙"]
    ].map(([label, value, icon]) => `
      <article class="stat-card"><div class="stat-icon">${icon}</div>
        <div><strong>${value}</strong><span>${label}</span></div></article>
    `).join("");
    try {
      renderAnalyticsCharts(report);
    } catch (error) {
      notify(error.message);
    }
    renderAnalyticsTable("#most-borrowed-table", report.most_borrowed_books, [
      row => `<strong>${escapeHtml(row.title)}</strong><span>${escapeHtml(row.book_id)}</span>`,
      row => escapeHtml(row.author),
      row => row.borrow_count
    ], "No borrowing records in this period.");
    renderAnalyticsTable("#active-students-table", report.most_active_students, [
      row => escapeHtml(row.full_name),
      row => escapeHtml(row.email),
      row => row.borrow_count
    ], "No student activity in this period.");
    renderAnalyticsTable("#overdue-table", report.overdue_books, [
      row => `<strong>${escapeHtml(row.title)}</strong><span>${escapeHtml(row.book_id)}</span>`,
      row => escapeHtml(row.full_name),
      row => row.due_at ? new Date(row.due_at).toLocaleDateString() : "—",
      row => row.overdue_days
    ], "No overdue books in this period.");
    renderAnalyticsTable("#category-table", report.category_statistics, [
      row => escapeHtml(row.category),
      row => row.book_count,
      row => row.total_copies,
      row => row.available_copies
    ], "No books found.");
  } catch (error) {
    notify(error.message);
  }
}

function exportAnalytics(format) {
  initializeAnalyticsDates();
  const params = new URLSearchParams({
    start_date: document.querySelector("#analytics-start").value,
    end_date: document.querySelector("#analytics-end").value
  });
  window.location.href = `/api/admin/analytics/export.${format}?${params}`;
}

function digitalBookCard(book) {
  const formats = new Set(book.available_formats || []);
  const readLink = book.read_format
    ? `<a class="digital-action primary" href="/api/digital-books/${book.id}/read?format=${encodeURIComponent(book.read_format)}" target="_blank" rel="noopener">Read online</a>`
    : "";
  const downloads = ["epub", "pdf"].filter(format => formats.has(format)).map(format => `
    <a class="digital-action" href="/api/digital-books/${book.id}/download?format=${format}">Download ${format.toUpperCase()}</a>
  `).join("");
  const cover = book.cover_url
    ? `<img src="${escapeHtml(book.cover_url)}" alt="${escapeHtml(book.title)} cover" loading="lazy">`
    : `<div class="digital-cover-placeholder"><span>OPEN ACCESS</span><strong>${escapeHtml(book.title)}</strong></div>`;
  const history = book.last_read_at
    ? `<p class="digital-history">Opened ${book.read_count} ${book.read_count === 1 ? "time" : "times"} · ${new Date(book.last_read_at).toLocaleDateString()}</p>`
    : "";
  return `
    <article class="digital-book-card">
      <div class="digital-cover-wrap">${cover}<span class="digital-rights-badge">Public domain · U.S.</span></div>
      <div class="digital-book-info">
        <p class="digital-category">${escapeHtml(book.category)}</p>
        <h2>${escapeHtml(book.title)}</h2>
        <span class="digital-author">${escapeHtml(book.author)}${book.publication_year ? ` · ${book.publication_year}` : ""}</span>
        <p class="digital-description">${escapeHtml(book.description)}</p>
        ${history}
        <span class="digital-source">Metadata: ${escapeHtml(book.metadata_source)}</span>
        <div class="digital-actions">${readLink}${downloads}</div>
      </div>
    </article>`;
}

async function loadDigitalCategories() {
  if (digitalCategoriesLoaded) return;
  const categories = await api("/api/digital-books/categories");
  document.querySelector("#digital-category").innerHTML =
    '<option value="">All categories</option>' +
    categories.map(category => `<option value="${escapeHtml(category)}">${escapeHtml(category)}</option>`).join("");
  digitalCategoriesLoaded = true;
}

function renderDigitalPagination(page, pages) {
  const el = document.querySelector("#digital-pagination");
  if (pages <= 1) {
    el.innerHTML = "";
    return;
  }
  const buttons = [];
  buttons.push(`<button data-digital-page="${page - 1}" ${page <= 1 ? "disabled" : ""}>←</button>`);
  for (let number = 1; number <= pages; number++) {
    if (number === 1 || number === pages || Math.abs(number - page) <= 1) {
      buttons.push(`<button data-digital-page="${number}" class="${number === page ? "active" : ""}">${number}</button>`);
    } else if (number === page - 2 || number === page + 2) {
      buttons.push("<span>…</span>");
    }
  }
  buttons.push(`<button data-digital-page="${page + 1}" ${page >= pages ? "disabled" : ""}>→</button>`);
  el.innerHTML = buttons.join("");
}

async function loadDigitalBooks(page = 1) {
  const grid = document.querySelector("#digital-grid");
  const filters = document.querySelector("#digital-filter-bar");
  try {
    await loadDigitalCategories();
    if (digitalView === "my") {
      filters.hidden = true;
      const data = await api("/api/digital-books/my");
      document.querySelector("#digital-results-note").textContent =
        `${data.items.length} title${data.items.length === 1 ? "" : "s"} in your reading history`;
      grid.innerHTML = data.items.length
        ? data.items.map(digitalBookCard).join("")
        : '<div class="empty-state">Open a free eBook to start your personal reading history.</div>';
      document.querySelector("#digital-pagination").innerHTML = "";
      return;
    }
    filters.hidden = false;
    const params = new URLSearchParams({
      page,
      limit: 20,
      search: document.querySelector("#digital-search").value.trim(),
      category: document.querySelector("#digital-category").value,
      sort: document.querySelector("#digital-sort").value
    });
    const data = await api(`/api/digital-books?${params}`);
    document.querySelector("#digital-results-note").textContent =
      `${data.total} verified public-domain title${data.total === 1 ? "" : "s"} · Page ${data.page} of ${Math.max(1, data.pages)}`;
    grid.innerHTML = data.items.length
      ? data.items.map(digitalBookCard).join("")
      : '<div class="empty-state">No digital books are synced yet. Run <code>python sync_digital_books.py</code> to import the verified free catalog.</div>';
    renderDigitalPagination(data.page, data.pages);
  } catch (error) {
    grid.innerHTML = `<div class="empty-state">${escapeHtml(error.message)}</div>`;
  }
}

function selectDigitalView(view) {
  digitalView = view;
  document.querySelectorAll(".digital-tab").forEach(button =>
    button.classList.toggle("active", button.dataset.digitalView === view));
  loadDigitalBooks(1);
}


async function loadLibrary(page = 1) {
  currentPage = page;
  const params = new URLSearchParams({
    page,
    limit: 24,
    search: document.querySelector("#global-search").value.trim(),
    category: document.querySelector("#category-filter")?.value || "",
    status: document.querySelector("#status-filter")?.value || "",
    sort: document.querySelector("#sort-filter")?.value || "title"
  });
  const data = await api(`/api/books?${params}`);
  allBooks = data.items;
  document.querySelector("#library-grid").innerHTML = allBooks.length
    ? allBooks.map(bookCard).join("")
    : '<div class="empty-state">No books match your search.</div>';
  populateCategories();
  renderPagination(data.page, data.pages);
  if (document.querySelector("#dashboard-page").hidden === false) {
    document.querySelector("#recent-grid").innerHTML ||= allBooks.slice(0, 8).map(bookCard).join("");
  }
}

async function populateCategories() {
  if (document.querySelector("#category-filter").dataset.loaded) return;
  const data = await api("/api/books?limit=100&page=1");
  const categories = [...new Set(data.items.map(book => book.category).filter(Boolean))].sort();
  document.querySelector("#category-filter").innerHTML =
    '<option value="">All categories</option>' +
    categories.map(category => `<option value="${escapeHtml(category)}">${escapeHtml(category)}</option>`).join("");
  document.querySelector("#category-filter").dataset.loaded = "true";
}

function renderPagination(page, pages) {
  const el = document.querySelector("#pagination");
  if (pages <= 1) {
    el.innerHTML = "";
    return;
  }
  let buttons = `<button data-page-go="${page - 1}" ${page <= 1 ? "disabled" : ""}>←</button>`;
  for (let number = 1; number <= pages; number++) {
    if (number === 1 || number === pages || Math.abs(number - page) <= 2) {
      buttons += `<button data-page-go="${number}" class="${number === page ? "active" : ""}">${number}</button>`;
    } else if (number === page - 3 || number === page + 3) {
      buttons += "<span>…</span>";
    }
  }
  buttons += `<button data-page-go="${page + 1}" ${page >= pages ? "disabled" : ""}>→</button>`;
  el.innerHTML = buttons;
}

async function openDetails(bookId) {
  const book = await api(`/api/books/${encodeURIComponent(bookId)}`);
  const similar = await api(`/api/recommendations/similar/${encodeURIComponent(bookId)}?limit=4`);
  const modal = document.querySelector("#detail-modal");
  document.querySelector("#detail-content").innerHTML = `
    <button class="detail-close" type="button">×</button>
    <div class="detail-layout">
      <img src="${escapeHtml(coverUrl(book))}" alt="${escapeHtml(book.title)} cover">
      <div class="detail-copy">
        <p class="eyebrow">${escapeHtml(book.category)}</p>
        <h2>${escapeHtml(book.title)}</h2>
        <h4>by ${escapeHtml(book.author)}</h4>
        <p>${escapeHtml(book.description || "No description has been added for this title.")}</p>
        <dl>
          <div><dt>Published</dt><dd>${escapeHtml(book.publication_year || "Unknown")}</dd></div>
          <div><dt>Status</dt><dd>${book.available_copies > 0 ? `${book.available_copies} available` : "Issued"}</dd></div>
          <div><dt>ISBN</dt><dd>${escapeHtml(book.isbn || "Not provided")}</dd></div>
          <div><dt>Publisher</dt><dd>${escapeHtml(book.publisher || "Not provided")}</dd></div>
        </dl>
        ${currentUser.role === "admin"
          ? `<button class="auth-submit" data-edit-detail="${escapeHtml(book.book_id)}">Edit book</button>`
          : book.available_copies > 0
            ? `<button class="auth-submit" data-borrow-detail="${escapeHtml(book.book_id)}">Borrow request</button>`
            : `<button class="auth-submit" data-reserve-detail="${escapeHtml(book.book_id)}">Reserve book</button>`}
        ${book.ebook_url ? `<a class="ebook-link" href="${escapeHtml(book.ebook_url)}" target="_blank" rel="noopener">Open freely accessible copy</a>` : ""}
        ${book.reviews?.length ? `<p class="rating">Average rating: ${book.average_rating}/5</p>` : ""}
        <div class="similar-section">
          <p class="eyebrow">SIMILAR BOOKS</p>
          <div class="similar-grid">
            ${similar.items.map(item => `
              <button class="similar-card" data-detail="${escapeHtml(item.book_id)}">
                <img src="${escapeHtml(coverUrl(item))}" alt="${escapeHtml(item.title)} cover">
                <span>${escapeHtml(item.title)}</span>
              </button>
            `).join("")}
          </div>
        </div>
      </div>
    </div>`;
  modal.showModal();
  document.querySelector(".detail-close").addEventListener("click", () => modal.close());
}

async function borrowBook(bookId) {
  try {
    await api(`/api/loans/${encodeURIComponent(bookId)}/request`, {method: "POST"});
    notify("Borrow request submitted");
    await loadLibrary(currentPage);
  } catch (error) {
    notify(error.message);
  }
}

async function reserveBook(bookId) {
  try {
    await api(`/api/reservations/${encodeURIComponent(bookId)}`, {method: "POST"});
    notify("Book reserved");
  } catch (error) {
    notify(error.message);
  }
}

async function loadLoans() {
  const loans = await api("/api/loans");
  document.querySelector("#loans-title").textContent = currentUser.role === "admin" ? "Issued books & requests" : "My borrowing";
  document.querySelector("#loans-table").innerHTML = loans.length ? loans.map(loan => `
    <tr>
      <td><strong>${escapeHtml(loan.title)}</strong><span>${escapeHtml(loan.author)}</span></td>
      <td>${escapeHtml(currentUser.role === "admin" ? loan.full_name : "You")}</td>
      <td>${loan.borrowed_at ? new Date(loan.borrowed_at).toLocaleDateString() : "Awaiting approval"}</td>
      <td>${loan.due_at ? new Date(loan.due_at).toLocaleDateString() : "—"}</td>
      <td><span class="table-status ${loan.request_status === "pending" ? "pending" : loan.overdue ? "overdue" : loan.return_status === "approved" ? "returned" : ""}">
        ${loan.request_status === "pending" ? "Pending borrow" : loan.return_status === "pending" ? "Pending return" : loan.return_status === "approved" ? "Returned" : loan.overdue ? "Overdue" : "Issued"}
      </span></td>
      <td>${currentUser.role === "admin" && loan.request_status === "pending"
        ? `<button class="icon-action" data-approve="${loan.id}">Approve</button><button class="icon-action danger" data-reject="${loan.id}">Reject</button>`
        : currentUser.role === "admin" && loan.return_status === "pending"
          ? `<button class="icon-action" data-return="${loan.id}">Approve return</button>`
          : currentUser.role === "student" && loan.request_status === "approved" && loan.return_status === "none"
            ? `<button class="icon-action" data-return-request="${loan.id}">Request return</button>` : ""}</td>
    </tr>
  `).join("") : '<tr><td colspan="6" class="empty-table">No borrowing activity yet.</td></tr>';
}

async function loadReservations() {
  const reservations = await api("/api/reservations");
  document.querySelector("#reservations-table").innerHTML = reservations.length ? reservations.map(row => `
    <tr><td><strong>${escapeHtml(row.title)}</strong></td><td>${escapeHtml(row.full_name)}</td>
    <td><span class="table-status returned">${escapeHtml(row.status)}</span></td>
    <td>${row.expires_at ? new Date(row.expires_at).toLocaleDateString() : "—"}</td></tr>
  `).join("") : '<tr><td colspan="4" class="empty-table">No reservations yet.</td></tr>';
}

async function loadUsers() {
  const users = await api("/api/users");
  document.querySelector("#users-table").innerHTML = users.map(user => `
    <tr><td><strong>${escapeHtml(user.full_name)}</strong></td><td>${escapeHtml(user.email)}</td>
    <td><span class="role-pill">${escapeHtml(user.role)}</span></td>
    <td>${new Date(user.created_at).toLocaleDateString()}</td>
    </tr>
  `).join("");
}

async function loadActivity() {
  const entries = await api("/api/activity");
  document.querySelector("#activity-table").innerHTML = entries.length ? entries.map(entry => `
    <tr><td><strong>${escapeHtml(entry.action)}</strong></td><td>${escapeHtml(entry.details)}</td>
    <td>${new Date(entry.created_at).toLocaleString()}</td></tr>
  `).join("") : '<tr><td colspan="3" class="empty-table">No activity yet.</td></tr>';
}

function openBookModal(book) {
  const modal = document.querySelector("#book-modal");
  const form = document.querySelector("#book-form");
  form.reset();
  form.dataset.mode = book ? "edit" : "add";
  form.dataset.bookId = book?.book_id || "";
  document.querySelector("#book-modal-title").textContent = book ? "Edit book" : "Add a book";
  if (book) {
    for (const [key, value] of Object.entries(book)) {
      if (form.elements[key]) form.elements[key].value = value ?? "";
    }
  }
  modal.showModal();
}

const bookModal = document.querySelector("#book-modal");
document.querySelectorAll("#add-book, #add-book-library").forEach(button =>
  button.addEventListener("click", () => openBookModal()));
document.querySelector(".close-modal").addEventListener("click", () => bookModal.close());

document.querySelector("#book-form").addEventListener("submit", async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const data = new FormData(form);
  const payload = {
    book_id: data.get("book_id"), title: data.get("title"), author: data.get("author"),
    category: data.get("category") || "General", description: data.get("description") || "",
    publication_year: data.get("publication_year") ? Number(data.get("publication_year")) : null,
    isbn: data.get("isbn") || "", publisher: data.get("publisher") || "",
    cover_url: data.get("cover_url") || "", ebook_url: data.get("ebook_url") || "",
    total_copies: data.get("total_copies") ? Number(data.get("total_copies")) : 1
  };
  try {
    let saved;
    if (form.dataset.mode === "edit") {
      saved = await api(`/api/books/${encodeURIComponent(form.dataset.bookId)}`, {
        method: "PUT", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload)
      });
    } else {
      saved = await api("/api/books", {
        method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload)
      });
    }
    const cover = data.get("cover");
    if (cover && cover.name) {
      const upload = new FormData();
      upload.append("file", cover);
      await api(`/api/books/${encodeURIComponent(saved.book_id)}/cover`, {method: "POST", body: upload});
    }
    bookModal.close();
    notify(form.dataset.mode === "edit" ? "Book updated" : "Book added");
    await loadLibrary(currentPage);
  } catch (error) {
    notify(error.message);
  }
});

document.querySelectorAll(".nav-link").forEach(button => button.addEventListener("click", async () => {
  document.querySelectorAll(".nav-link").forEach(item => item.classList.remove("active"));
  button.classList.add("active");
  document.querySelectorAll(".content").forEach(section => section.hidden = true);
  document.querySelector(`#${button.dataset.page}-page`).hidden = false;
  if (button.dataset.page === "loans") await loadLoans();
  if (button.dataset.page === "digital-library") await loadDigitalBooks(1);
  if (button.dataset.page === "reservations") await loadReservations();
  if (button.dataset.page === "users") await loadUsers();
  if (button.dataset.page === "analytics") await loadAnalytics();
  if (button.dataset.page === "activity") await loadActivity();
  document.querySelector(".sidebar").classList.remove("open");
}));

document.querySelectorAll(".digital-tab").forEach(button =>
  button.addEventListener("click", () => selectDigitalView(button.dataset.digitalView)));
document.querySelector("#my-digital-books").addEventListener("click", () => selectDigitalView("my"));
document.querySelector("#digital-search").addEventListener("input", () => {
  clearTimeout(digitalSearchTimer);
  digitalSearchTimer = setTimeout(() => loadDigitalBooks(1), 250);
});
document.querySelector("#digital-category").addEventListener("change", () => loadDigitalBooks(1));
document.querySelector("#digital-sort").addEventListener("change", () => loadDigitalBooks(1));
document.querySelector("#digital-pagination").addEventListener("click", event => {
  const button = event.target.closest("[data-digital-page]");
  if (button && !button.disabled) loadDigitalBooks(Number(button.dataset.digitalPage));
});

document.querySelector("#analytics-filters").addEventListener("submit", event => {
  event.preventDefault();
  loadAnalytics();
});
document.querySelector("#export-analytics-pdf").addEventListener("click", () => exportAnalytics("pdf"));
document.querySelector("#export-analytics-xlsx").addEventListener("click", () => exportAnalytics("xlsx"));
document.querySelector("#create-database-backup").addEventListener("click", async () => {
  try {
    const result = await api("/api/admin/backup", {method: "POST"});
    notify(`Backup created: ${result.filename}`);
  } catch (error) {
    notify(error.message);
  }
});
document.querySelector("#print-analytics").addEventListener("click", () => {
  document.body.classList.add("print-analytics");
  window.print();
});
window.addEventListener("afterprint", () => document.body.classList.remove("print-analytics"));

document.querySelector("#global-search").addEventListener("input", () => loadLibrary(1));
document.querySelector("#category-filter").addEventListener("change", () => loadLibrary(1));
document.querySelector("#status-filter").addEventListener("change", () => loadLibrary(1));
document.querySelector("#sort-filter").addEventListener("change", () => loadLibrary(1));
document.querySelector("#mobile-menu").addEventListener("click", () =>
  document.querySelector(".sidebar").classList.toggle("open"));
document.querySelector("#theme-toggle").addEventListener("click", () => {
  document.body.classList.toggle("dark");
  localStorage.setItem("library-theme", document.body.classList.contains("dark") ? "dark" : "light");
});
if (localStorage.getItem("library-theme") === "dark") document.body.classList.add("dark");
document.querySelector("#save-preferences").addEventListener("click", async () => {
  const favorite_categories = [...document.querySelectorAll("#preference-options input:checked")]
    .map(input => input.value);
  try {
    await api("/api/preferences", {
      method: "PUT",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({favorite_categories})
    });
    notify("Reading interests updated");
    await loadDashboard();
  } catch (error) {
    notify(error.message);
  }
});
document.querySelectorAll("[data-go]").forEach(button =>
  button.addEventListener("click", () => document.querySelector(`[data-page="${button.dataset.go}"]`).click()));

document.querySelector("#pagination").addEventListener("click", event => {
  const button = event.target.closest("[data-page-go]");
  if (button && !button.disabled) loadLibrary(Number(button.dataset.pageGo));
});

document.querySelector("#notification-button").addEventListener("click", async () => {
  await loadNotifications(true);
});

async function loadNotifications(open = false) {
  try {
    const data = await api("/api/notifications/center?limit=50");
    const badge = document.querySelector("#unread-count");
    badge.hidden = data.unread_count === 0;
    badge.textContent = data.unread_count > 99 ? "99+" : data.unread_count;
    document.querySelector("#notification-history").innerHTML = data.items.length
      ? data.items.map(item => `
        <button class="notification-item ${item.is_read ? "" : "unread"}" data-notification="${item.id}">
          <strong>${escapeHtml(item.title)}</strong>
          <span>${escapeHtml(item.message)}</span>
          <time>${new Date(item.created_at).toLocaleString()}</time>
        </button>
      `).join("")
      : '<p class="empty-state">You have no notifications yet.</p>';
    if (open) document.querySelector("#notifications-modal").showModal();
  } catch (error) {
    notify(error.message);
  }
}

document.querySelector(".close-notifications").addEventListener("click", () =>
  document.querySelector("#notifications-modal").close());
document.querySelector("#mark-all-read").addEventListener("click", async () => {
  try {
    await api("/api/notifications/read", {method: "POST"});
    await loadNotifications();
  } catch (error) { notify(error.message); }
});
document.querySelector("#notification-history").addEventListener("click", async event => {
  const item = event.target.closest("[data-notification]");
  if (!item) return;
  try {
    await api(`/api/notifications/${item.dataset.notification}/read`, {method: "POST"});
    await loadNotifications();
  } catch (error) { notify(error.message); }
});

document.querySelector("#notification-settings").addEventListener("click", async () => {
  try {
    const preferences = await api("/api/notification-preferences");
    const form = document.querySelector("#notification-preferences-form");
    Object.entries(preferences).forEach(([key, value]) => {
      if (form.elements[key]) form.elements[key].checked = value;
    });
    document.querySelector("#notification-preferences-modal").showModal();
  } catch (error) { notify(error.message); }
});
document.querySelector(".close-notification-preferences").addEventListener("click", () =>
  document.querySelector("#notification-preferences-modal").close());
document.querySelector("#notification-preferences-form").addEventListener("submit", async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const preferences = {};
  for (const name of ["email_enabled", "issue_confirmation", "return_confirmation",
    "due_reminders", "overdue_alerts", "reservation_alerts"]) {
    preferences[name] = form.elements[name].checked;
  }
  try {
    await api("/api/notification-preferences", {
      method: "PUT",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(preferences)
    });
    document.querySelector("#notification-preferences-modal").close();
    notify("Notification preferences saved");
  } catch (error) { notify(error.message); }
});

document.addEventListener("click", async event => {
  const detail = event.target.closest("[data-detail]");
  const borrow = event.target.closest("[data-borrow]");
  const borrowDetail = event.target.closest("[data-borrow-detail]");
  const reserve = event.target.closest("[data-reserve]");
  const reserveDetail = event.target.closest("[data-reserve-detail]");
  const edit = event.target.closest("[data-edit]");
  const editDetail = event.target.closest("[data-edit-detail]");
  const approved = event.target.closest("[data-approve]");
  const rejected = event.target.closest("[data-reject]");
  const returned = event.target.closest("[data-return]");
  const returnRequest = event.target.closest("[data-return-request]");
  const codes = event.target.closest("[data-codes]");

  if (detail) await openDetails(detail.dataset.detail);
  if (borrow) await borrowBook(borrow.dataset.borrow);
  if (borrowDetail) await borrowBook(borrowDetail.dataset.borrowDetail);
  if (reserve) await reserveBook(reserve.dataset.reserve);
  if (reserveDetail) await reserveBook(reserveDetail.dataset.reserveDetail);
  if (edit) openBookModal(allBooks.find(book => book.book_id === edit.dataset.edit));
  if (editDetail) openBookModal(allBooks.find(book => book.book_id === editDetail.dataset.editDetail));
  if (codes) await openBookCodes(codes.dataset.codes);

  if (approved) {
    try {
      await api(`/api/loans/${approved.dataset.approve}/approve`, {method: "POST"});
      notify("Borrow request approved");
      await loadLoans();
      await loadDashboard();
    } catch (error) { notify(error.message); }
  }
  if (rejected) {
    try {
      await api(`/api/loans/${rejected.dataset.reject}/reject?reason=Request%20rejected`, {method: "POST"});
      notify("Borrow request rejected");
      await loadLoans();
    } catch (error) { notify(error.message); }
  }
  if (returned) {
    try {
      await api(`/api/loans/${returned.dataset.return}/return`, {method: "POST"});
      notify("Return approved");
      await loadLoans();
      await loadDashboard();
    } catch (error) { notify(error.message); }
  }
  if (returnRequest) {
    try {
      await api(`/api/loans/${returnRequest.dataset.returnRequest}/return-request`, {method: "POST"});
      notify("Return request submitted");
      await loadLoans();
    } catch (error) { notify(error.message); }
  }
  const deleteBook = event.target.closest("[data-delete]");
  if (deleteBook) {
    if (!window.confirm("Delete this book safely?")) return;
    try {
      await api(`/api/books/${encodeURIComponent(deleteBook.dataset.delete)}`, {method: "DELETE"});
      notify("Book deleted");
      await loadLibrary(currentPage);
      await loadDashboard();
    } catch (error) { notify(error.message); }
  }
});

document.querySelector("#logout").addEventListener("click", async () => {
  await api("/api/auth/logout", {method: "POST"});
  resetChatbot();
  currentUser = null;
  app.hidden = true;
  authScreen.hidden = false;
  setAuthMode("login");
});

let qrScanner = null;
let lastScannedCode = "";

async function openBookCodes(bookId) {
  try {
    const codes = await api(`/api/codes/${encodeURIComponent(bookId)}`);
    const modal = document.querySelector("#detail-modal");
    document.querySelector("#detail-content").innerHTML = `
      <button class="detail-close" type="button">×</button>
      <div class="code-dialog">
        <div>
          <p class="eyebrow">BOOK IDENTIFIERS</p>
          <h2>QR code & barcode</h2>
        </div>
        <div class="code-grid">
          <article><img src="${escapeHtml(codes.qr_image_url)}" alt="QR code"><strong>QR code</strong>
            <a class="icon-action" href="${escapeHtml(codes.qr_image_url)}" download>Download QR</a></article>
          <article><img src="${escapeHtml(codes.barcode_image_url)}" alt="Barcode"><strong>${escapeHtml(codes.barcode)}</strong>
            <a class="icon-action" href="${escapeHtml(codes.barcode_image_url)}" download>Download barcode</a></article>
        </div>
        <button class="auth-submit" id="print-codes" type="button">Print labels</button>
      </div>`;
    modal.showModal();
    document.querySelector(".detail-close").addEventListener("click", () => modal.close());
    document.querySelector("#print-codes").addEventListener("click", () => window.print());
  } catch (error) {
    notify(error.message);
  }
}

async function resolveScannedCode(code) {
  if (!code) return;
  lastScannedCode = code.trim();
  document.querySelector("#manual-code").value = lastScannedCode;
  try {
    const book = await api(`/api/scan/resolve?code=${encodeURIComponent(lastScannedCode)}`);
    document.querySelector("#scan-result-content").innerHTML = `
      <article class="scan-book">
        <img src="${escapeHtml(coverUrl(book))}" alt="${escapeHtml(book.title)}">
        <div><strong>${escapeHtml(book.title)}</strong><span>${escapeHtml(book.author)}</span>
        <span>${escapeHtml(book.available_copies)} available</span></div>
      </article>`;
  } catch (error) {
    notify(error.message);
  }
}

function startQrScanner() {
  if (!window.Html5Qrcode) {
    notify("QR scanner library could not be loaded");
    return;
  }
  qrScanner = qrScanner || new Html5Qrcode("qr-reader");
  qrScanner.start(
    {facingMode: "environment"},
    {fps: 10, qrbox: {width: 240, height: 240}},
    decoded => resolveScannedCode(decoded),
    () => {}
  ).catch(error => notify(error.message || "Unable to start camera"));
}

async function stopQrScanner() {
  if (qrScanner) {
    try { await qrScanner.stop(); } catch (_) {}
  }
}

document.querySelector("#start-scanner").addEventListener("click", startQrScanner);
document.querySelector("#stop-scanner").addEventListener("click", stopQrScanner);
document.querySelector("#resolve-code").addEventListener("click", () =>
  resolveScannedCode(document.querySelector("#manual-code").value));
document.querySelector("#scan-issue").addEventListener("click", async () => {
  if (!lastScannedCode) {
    notify("Scan or enter a book code first");
    return;
  }
  const studentEmail = document.querySelector("#issue-email").value.trim();
  if (!studentEmail) {
    notify("Enter the student email");
    return;
  }
  try {
    const result = await api("/api/scan/issue", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({code: lastScannedCode, student_email: studentEmail})
    });
    notify(result.message);
  } catch (error) {
    notify(error.message);
  }
});
document.querySelector("#scan-return").addEventListener("click", async () => {
  if (!lastScannedCode) {
    notify("Scan or enter a book code first");
    return;
  }
  try {
    const result = await api("/api/scan/return", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({code: lastScannedCode})
    });
    notify(result.message);
  } catch (error) {
    notify(error.message);
  }
});

function addChatMessage(message, role) {
  const item = document.createElement("div");
  item.className = `chat-message ${role}-message`;
  const text = document.createElement("p");
  text.textContent = message;
  item.append(text);
  document.querySelector("#chatbot-messages").append(item);
  return item;
}

function addChatResults(response) {
  const messages = document.querySelector("#chatbot-messages");
  if (response.books?.length) {
    response.books.forEach(book => {
      const card = document.createElement("article");
      card.className = "chat-result";
      const title = document.createElement("strong");
      title.textContent = book.title;
      const detail = document.createElement("span");
      detail.textContent = [
        book.author || "Unknown author",
        book.category || "Uncategorized",
        book.publication_year || "Year unknown"
      ].join(" · ");
      const availability = document.createElement("span");
      availability.textContent = book.available_copies > 0
        ? `${book.available_copies} of ${book.total_copies} copies available`
        : "Currently unavailable";
      card.append(title, detail, availability);
      const publication = [book.publisher, book.isbn && `ISBN ${book.isbn}`].filter(Boolean).join(" · ");
      if (publication) {
        const publicationInfo = document.createElement("span");
        publicationInfo.textContent = publication;
        card.append(publicationInfo);
      }
      if (book.description) {
        const description = document.createElement("p");
        description.className = "chat-result-text";
        description.textContent = book.description;
        card.append(description);
      }
      messages.append(card);
    });
  }
  if (response.categories?.length) {
    const categories = document.createElement("p");
    categories.className = "chat-result-text";
    categories.textContent = response.categories.join(" · ");
    messages.append(categories);
  }
  if (response.loans?.length) {
    response.loans.forEach(loan => {
      const card = document.createElement("article");
      card.className = "chat-result";
      const title = document.createElement("strong");
      title.textContent = loan.title;
      const state = document.createElement("span");
      state.textContent = `Status: ${loan.status}`;
      card.append(title, state);
      if (loan.due_at) {
        const dueDate = document.createElement("span");
        dueDate.textContent = `Due: ${new Date(loan.due_at).toLocaleDateString()}`;
        card.append(dueDate);
      }
      if (loan.remaining_days !== null) {
        const remaining = document.createElement("span");
        remaining.textContent = loan.overdue
          ? `${Math.abs(loan.remaining_days)} day(s) overdue`
          : `${loan.remaining_days} day(s) remaining`;
        card.append(remaining);
      }
      messages.append(card);
    });
  }
}

document.querySelector("#chatbot-toggle").addEventListener("click", () => {
  const panel = document.querySelector("#chatbot-panel");
  panel.hidden = !panel.hidden;
  document.querySelector("#chatbot-toggle").setAttribute("aria-expanded", String(!panel.hidden));
  if (!panel.hidden) document.querySelector("#chatbot-input").focus();
});
document.querySelector("#chatbot-close").addEventListener("click", () => {
  document.querySelector("#chatbot-panel").hidden = true;
  document.querySelector("#chatbot-toggle").setAttribute("aria-expanded", "false");
});
document.querySelector("#chatbot-messages").addEventListener("click", event => {
  const suggestion = event.target.closest("[data-chat-suggestion]");
  if (!suggestion) return;
  document.querySelector("#chatbot-input").value = suggestion.dataset.chatSuggestion;
  document.querySelector("#chatbot-form").requestSubmit();
});
document.querySelector("#chatbot-form").addEventListener("submit", async event => {
  event.preventDefault();
  const input = document.querySelector("#chatbot-input");
  const message = input.value.trim();
  if (!message) return;
  addChatMessage(message, "user");
  input.value = "";
  const submit = event.currentTarget.querySelector('button[type="submit"]');
  submit.disabled = true;
  const pending = addChatMessage("Searching the library...", "assistant");
  try {
    const response = await api("/api/chatbot", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({message})
    });
    pending.remove();
    addChatMessage(response.message, "assistant");
    addChatResults(response);
  } catch (error) {
    pending.textContent = error.message;
  } finally {
    submit.disabled = false;
    document.querySelector("#chatbot-messages").scrollTop =
      document.querySelector("#chatbot-messages").scrollHeight;
    input.focus();
  }
});

const existingDeleteAction = null;

restoreSession();

// Manage Profile functionality

const profileDialog = document.querySelector("#profile-dialog");
const profileForm = document.querySelector("#profile-form");

document.querySelector("#manage-profile").addEventListener("click", () => {
    document.querySelector("#edit-full-name").value = currentUser.full_name;
    document.querySelector("#edit-email").value = currentUser.email || "";
    document.querySelector("#edit-role").value =
        currentUser.role === "admin" ? "Administrator" : "Member";

    profileDialog.showModal();
});

document.querySelector("#cancel-profile").addEventListener("click", () => {
    profileDialog.close();
});

profileForm.addEventListener("submit", async (event) => {
    event.preventDefault();

    const fullName = document.querySelector("#edit-full-name").value.trim();

    try {
        await api("/api/auth/me", {
            method: "PATCH",
            headers: {
                "Content-Type": "application/json"
            },
            body: JSON.stringify({
                full_name: fullName
            })
        });

        currentUser = await api("/api/auth/me");

        profileDialog.close();
        await showApp();

        notify("Profile updated successfully");
    } catch (error) {
        notify(error.message);
    }
});