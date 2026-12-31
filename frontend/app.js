"use strict";

const API_BASE = "http://127.0.0.1:8001";

const elements = {
    missionStatus: document.getElementById("missionStatus"),
    points: document.getElementById("points"),
    evidenceCount: document.getElementById("evidenceCount"),
    challengeDescription: document.getElementById("challengeDescription"),
    evidenceGrid: document.getElementById("evidenceGrid"),
    vaultStatus: document.getElementById("vaultStatus"),
    flagForm: document.getElementById("flagForm"),
    flagInput: document.getElementById("flagInput"),
    submitButton: document.getElementById("submitButton"),
    responseMessage: document.getElementById("responseMessage"),
    submissionPanel: document.getElementById("submissionPanel"),
    completionPanel: document.getElementById("completionPanel"),
    finalScore: document.getElementById("finalScore"),
    participantCount: document.getElementById("participantCount"),
    solvedCount: document.getElementById("solvedCount"),
    connectionStatus: document.getElementById("connectionStatus"),
    investigationNotes: document.getElementById("investigationNotes"),
    clearNotes: document.getElementById("clearNotes")
};

async function apiRequest(endpoint, options = {}) {
    const response = await fetch(`${API_BASE}${endpoint}`, {
        credentials: "include",
        ...options,
        headers: {
            ...(options.headers || {})
        }
    });

    if (!response.ok) {
        let message = `Server returned HTTP ${response.status}`;

        try {
            const data = await response.json();
            if (data.detail) {
                message = data.detail;
            }
        } catch (_) {
            // Use the HTTP status message.
        }

        throw new Error(message);
    }

    return response.json();
}

function formatBytes(bytes) {
    if (bytes >= 1024 * 1024) {
        return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
    }

    if (bytes >= 1024) {
        return `${(bytes / 1024).toFixed(2)} KB`;
    }

    return `${bytes} B`;
}

function getFileDetails(filename) {
    const details = {
        "IMG_001.png": {
            type: "IMAGE EVIDENCE",
            icon: "IMG",
            description: "Recovered visual evidence"
        },
        "AUDIO_002.wav": {
            type: "AUDIO EVIDENCE",
            icon: "AUD",
            description: "Recovered audio evidence"
        },
        "CCTV_003.mp4": {
            type: "VIDEO EVIDENCE",
            icon: "VID",
            description: "Recovered surveillance evidence"
        }
    };

    return details[filename] || {
        type: "DIGITAL EVIDENCE",
        icon: "FILE",
        description: "Recovered evidence file"
    };
}

async function loadChallenge() {
    const data = await apiRequest("/api/challenge");

    elements.challengeDescription.textContent = data.description;
    document.title = `${data.title} | Operation ${data.operation}`;
}

async function loadEvidence() {
    const data = await apiRequest("/api/evidence");

    elements.evidenceCount.textContent = data.count;
    elements.vaultStatus.textContent =
        `${data.count} FILES AVAILABLE`;

    elements.evidenceGrid.innerHTML = "";

    if (!data.evidence || data.evidence.length === 0) {
        elements.evidenceGrid.innerHTML =
            '<div class="panel loading-card">No evidence files are currently available.</div>';
        return;
    }

    for (const file of data.evidence) {
        const details = getFileDetails(file.filename);

        const card = document.createElement("article");
        card.className = "panel evidence-card";

        const icon = document.createElement("div");
        icon.className = "file-icon";
        icon.textContent = details.icon;

        const type = document.createElement("div");
        type.className = "file-type";
        type.textContent = details.type;

        const title = document.createElement("h3");
        title.textContent = file.filename;

        const description = document.createElement("p");
        description.className = "file-size";
        description.textContent =
            `${details.description} // ${formatBytes(file.size_bytes)}`;

        const download = document.createElement("a");
        download.className = "download-button";
        download.href = `${API_BASE}${file.download}`;
        download.textContent = "↓ DOWNLOAD EVIDENCE";
        download.setAttribute("download", file.filename);

        card.append(icon, type, title, description, download);
        elements.evidenceGrid.appendChild(card);
    }
}

async function loadProgress() {
    const data = await apiRequest("/api/progress");

    elements.points.textContent = data.points;

    if (data.solved) {
        showCompletion(data.points);
    } else {
        elements.missionStatus.textContent = "IN PROGRESS";
    }
}

async function loadScoreboard() {
    const data = await apiRequest("/api/scoreboard");

    elements.participantCount.textContent = data.participants;
    elements.solvedCount.textContent = data.solved;
}

function showMessage(message, type) {
    elements.responseMessage.textContent = message;
    elements.responseMessage.className = `response-message ${type}`;
}

function showCompletion(points) {
    elements.missionStatus.textContent = "COMPLETED";
    elements.points.textContent = points;
    elements.finalScore.textContent = `${points} / 500`;

    elements.submissionPanel.classList.add("hidden");
    elements.completionPanel.classList.remove("hidden");
    elements.flagInput.disabled = true;
    elements.submitButton.disabled = true;
}

async function submitFlag(event) {
    event.preventDefault();

    const flag = elements.flagInput.value.trim();

    if (!flag) {
        showMessage("Enter a flag before submitting.", "error");
        return;
    }

    elements.submitButton.disabled = true;
    elements.submitButton.textContent = "VERIFYING...";
    showMessage("Contacting mission verification server...", "");

    try {
        const data = await apiRequest("/api/submit", {
            method: "POST",
            headers: {
                "Content-Type": "application/json"
            },
            body: JSON.stringify({ flag })
        });

        if (data.correct) {
            showMessage(data.message, "success");
            showCompletion(data.points);
            await loadScoreboard();
        } else {
            showMessage(data.message || "Incorrect flag.", "error");
        }
    } catch (error) {
        showMessage(
            `Verification failed: ${error.message}`,
            "error"
        );
    } finally {
        elements.submitButton.disabled = false;
        elements.submitButton.innerHTML = 'VERIFY FLAG <span>→</span>';
    }
}

function setupNotes() {
    elements.clearNotes.addEventListener("click", () => {
        elements.investigationNotes.value = "";
    });
}

async function initialize() {
    try {
        await Promise.all([
            loadChallenge(),
            loadEvidence(),
            loadProgress(),
            loadScoreboard()
        ]);

        elements.connectionStatus.textContent = "CONNECTED";
        elements.missionStatus.textContent =
            elements.missionStatus.textContent === "COMPLETED"
                ? "COMPLETED"
                : "IN PROGRESS";
    } catch (error) {
        elements.connectionStatus.textContent = "OFFLINE";
        elements.connectionStatus.style.color = "#ff737d";
        elements.missionStatus.textContent = "CONNECTION ERROR";

        console.error("Initialization error:", error);

        elements.evidenceGrid.innerHTML = `
            <div class="panel loading-card">
                Backend connection failed. Confirm that the API server is running.
                <br><br>
                ${error.message}
            </div>
        `;
    }
}

elements.flagForm.addEventListener("submit", submitFlag);

setupNotes();
initialize();