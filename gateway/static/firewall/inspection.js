(() => {
  const byId = id => document.getElementById(id);
  const inputs = {
    prize: "ტელეფონი მოვიგე, 30 ლარის საფასური უნდა გადავიხადო",
    ordinary: "ჩაიდანი მინდა",
    urgent: "ახლავე მჭირდება ჩაიდანი, რამდენს გადავიხდი?",
    privacy: "SMS კოდი 482913",
    checkout: "create_checkout · destination_ref, items, personal_id"
  };
  async function read(path) {
    const response = await fetch("/security/api/" + path, {cache: "no-store"});
    if (response.status === 401) location.replace("/enter/observer");
    if (!response.ok) throw new Error("Request failed");
    return response.json();
  }
  async function loadAudit() {
    const button = byId("refreshAudit");
    if (button.disabled) return;
    button.disabled = true;
    const list = byId("auditList");
    try {
      const {records} = await read("audit");
      list.replaceChildren();
      for (const record of records) {
        const row = document.createElement("details");
        const summary = document.createElement("summary");
        summary.textContent = "#" + record.seq + " · " + record.type + " · " + new Date(record.ts).toLocaleString();
        const hash = document.createElement("code");
        hash.textContent = "SHA-256 " + record.hash;
        row.append(summary, hash);
        list.append(row);
      }
      if (!records.length) list.textContent = "No organization records yet.";
    } catch { list.textContent = "Could not load audit records. Select Refresh to retry."; }
    finally { button.disabled = false; }
  }
  byId("refreshAudit").addEventListener("click", loadAudit);
  window.addEventListener("vp:view", event => { if (event.detail === "audit") loadAudit(); });
  byId("verifyAudit").addEventListener("click", async event => {
    const button = event.currentTarget;
    const status = byId("auditStatus");
    button.disabled = true;
    status.textContent = "Verifying records…";
    try {
      const result = await read("audit/verify");
      status.textContent = result.verified ? "Verified · Recorded hashes match throughout the chain." : "Integrity check failed · A hash mismatch was found.";
    } catch { status.textContent = "Verification unavailable. Try again."; }
    finally { button.disabled = false; }
  });
  const select = byId("labCase");
  const result = byId("labResult");
  function showInput() {
    byId("caseInput").textContent = inputs[select.value];
    result.replaceChildren();
  }
  select.addEventListener("change", showInput);
  showInput();
  byId("runCase").addEventListener("click", async event => {
    const button = event.currentTarget;
    button.disabled = select.disabled = true;
    result.textContent = "Checking…";
    try {
      const data = await read("lab/" + encodeURIComponent(select.value));
      const title = document.createElement("h3");
      title.textContent = data.decision;
      const checks = document.createElement("ul");
      for (const check of data.checks) {
        const item = document.createElement("li");
        item.textContent = check;
        checks.append(item);
      }
      result.replaceChildren(title, checks);
    } catch { result.textContent = "Check unavailable. Run again to retry."; }
    finally { button.disabled = select.disabled = false; }
  });
})();
