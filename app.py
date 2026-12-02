import base64
import json
import re
from datetime import date
from pathlib import Path

import fitz  # PyMuPDF
import pandas as pd
import requests
import streamlit as st
from bs4 import BeautifulSoup

# --- INSTÄLLNINGAR (enkla att redigera) ---
TOP_ANTAL = 10
LOCAL_DATA_FILE = Path(__file__).parent / "topplista.json"
GITHUB_DATA_PATH = "topplista.json"

CO2_PATTERN = re.compile(r"(\d+(?:[.,]\d+)?)\s*kg\s*co[2₂]e", re.IGNORECASE)
GRADE_PATTERN = re.compile(r"\b([A-E])\b")
WEEK_PATTERN = re.compile(r"^\s*(\d{1,2})\s*!?\s*$")
WEEKDAYS = {"måndag", "tisdag", "onsdag", "torsdag", "fredag", "lördag", "söndag"}
STOP_PHRASES = (
    "ändringar på menyn",
    "från kl.",
    "fråga oss",
    "gluten (",
    "klimato",
    "https://",
)


def _github_config() -> tuple[str | None, str | None]:
    try:
        token = str(st.secrets.get("GITHUB_TOKEN", "")).strip()
        repo = str(st.secrets.get("GITHUB_REPO", "")).strip()
        if token and repo:
            return token, repo
    except Exception:
        pass
    return None, None


def _admin_losenord() -> str:
    try:
        return str(st.secrets.get("ADMIN_LOSENORD", "")).strip()
    except Exception:
        return ""


def _github_headers(token: str) -> dict:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def ladda_data() -> list[dict]:
    token, repo = _github_config()
    if token and repo:
        url = f"https://api.github.com/repos/{repo}/contents/{GITHUB_DATA_PATH}"
        svar = requests.get(url, headers=_github_headers(token), timeout=15)
        if svar.status_code == 404:
            return []
        svar.raise_for_status()
        innehall = base64.b64decode(svar.json()["content"]).decode("utf-8")
        return json.loads(innehall)

    if LOCAL_DATA_FILE.exists():
        return json.loads(LOCAL_DATA_FILE.read_text(encoding="utf-8"))
    return []


def spara_data(ratter: list[dict]) -> None:
    json_text = json.dumps(ratter, ensure_ascii=False, indent=2)
    token, repo = _github_config()

    if token and repo:
        url = f"https://api.github.com/repos/{repo}/contents/{GITHUB_DATA_PATH}"
        headers = _github_headers(token)

        # Hämta nuvarande fil-ID (sha) om filen redan finns
        sha = None
        koll = requests.get(url, headers=headers, timeout=15)
        if koll.status_code == 200:
            sha = koll.json().get("sha")
        elif koll.status_code != 404:
            koll.raise_for_status()

        payload = {
            "message": f"Uppdatera topplista ({date.today().isoformat()})",
            "content": base64.b64encode(json_text.encode("utf-8")).decode("ascii"),
        }
        if sha:
            payload["sha"] = sha

        svar = requests.put(url, headers=headers, json=payload, timeout=20)
        svar.raise_for_status()
        return

    LOCAL_DATA_FILE.write_text(json_text, encoding="utf-8")


def extrahera_text_fran_pdf(pdf_bytes: bytes) -> str:
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    return "\n".join(sida.get_text("text") for sida in doc)


def extrahera_text_fran_html(html_bytes: bytes) -> str:
    soup = BeautifulSoup(html_bytes.decode("utf-8", errors="ignore"), "html.parser")
    for tag in soup.find_all(True):
        for attr in ("alt", "title", "aria-label"):
            val = tag.get(attr)
            if isinstance(val, str) and CO2_PATTERN.search(val):
                tag.append(f" {val} ")
    return soup.get_text(separator="\n")


def hitta_vecka(text: str) -> str:
    iso_ar, iso_vecka, _ = date.today().isocalendar()
    for rad in text.splitlines()[:15]:
        m = WEEK_PATTERN.match(rad.strip())
        if m:
            v = int(m.group(1))
            if 1 <= v <= 53:
                return f"{iso_ar}-V{v:02d}"
    return f"{iso_ar}-V{iso_vecka:02d}"


def tolka_villa_oscar_meny(text: str, vecka_str: str) -> list[dict]:
    rader = [r.strip() for r in text.splitlines() if r.strip()]

    # 1. Leta efter rader som redan har kg CO2e
    hittade_med_co2 = []
    for i, rad in enumerate(rader):
        match = CO2_PATTERN.search(rad)
        if not match:
            continue
        co2_varde = float(match.group(1).replace(",", "."))
        rensad = rad.replace(match.group(0), " ")
        betyg_m = GRADE_PATTERN.search(rensad)
        betyg = betyg_m.group(1) if betyg_m else "-"

        fore = rad[: match.start()].strip(" -–|:•()☑")
        if len(fore) >= 4:
            namn = fore
        elif i > 0:
            namn = rader[i - 1].strip(" -–|:•☑")
        else:
            namn = "Okänd rätt"

        hittade_med_co2.append(
            {"ratt": namn, "co2e": co2_varde, "betyg": betyg, "vecka": vecka_str}
        )

    if hittade_med_co2:
        return hittade_med_co2

    # 2. Reservläge: läs ut veckans rätter mellan Måndag och sidfoten
    startat = False
    ratter_namn: list[str] = []
    for rad in rader:
        lower = rad.lower()
        if lower == "måndag":
            startat = True
            continue
        if not startat:
            continue
        if any(lower.startswith(stop) for stop in STOP_PHRASES):
            break
        if lower in WEEKDAYS or rad in {"☑", "☐", "-", "•"} or re.fullmatch(r"\d+/\d+", rad):
            continue

        if ratter_namn and rad[0].islower():
            ratter_namn[-1] = f"{ratter_namn[-1]} – {rad}"
        else:
            ratter_namn.append(rad)

    return [
        {"ratt": namn, "co2e": 0.0, "betyg": "-", "vecka": vecka_str}
        for namn in ratter_namn
    ]


def rensa_och_validera(rader: list[dict]) -> list[dict]:
    giltiga = []
    for rad in rader:
        namn = rad.get("ratt")
        if namn is None or pd.isna(namn) or not str(namn).strip():
            continue
        co2_ra = rad.get("co2e", 0.0)
        co2_varde = 0.0 if (co2_ra is None or pd.isna(co2_ra)) else float(co2_ra)
        betyg_ra = rad.get("betyg", "-")
        betyg = "-" if (betyg_ra is None or pd.isna(betyg_ra)) else str(betyg_ra).strip().upper()
        if betyg not in {"A", "B", "C", "D", "E"}:
            betyg = "-"
        vecka_ra = rad.get("vecka", "")
        vecka = "" if (vecka_ra is None or pd.isna(vecka_ra)) else str(vecka_ra).strip()

        giltiga.append(
            {
                "ratt": str(namn).strip(),
                "co2e": round(co2_varde, 2),
                "betyg": betyg,
                "vecka": vecka,
                "senast_sedd": str(rad.get("senast_sedd") or date.today().isoformat()),
            }
        )
    return sorted(giltiga, key=lambda x: x["co2e"], reverse=True)


def sla_ihop_ratter(befintliga: list[dict], nya: list[dict]) -> tuple[list[dict], int]:
    index = {r["ratt"].strip().lower(): r for r in befintliga}
    antal_nya = 0

    for ny in rensa_och_validera(nya):
        nyckel = ny["ratt"].lower()
        if nyckel not in index:
            index[nyckel] = ny
            antal_nya += 1
        else:
            index[nyckel]["senast_sedd"] = date.today().isoformat()
            if ny["vecka"]:
                index[nyckel]["vecka"] = ny["vecka"]
            if ny["co2e"] > index[nyckel]["co2e"]:
                index[nyckel]["co2e"] = ny["co2e"]
            if ny["betyg"] != "-":
                index[nyckel]["betyg"] = ny["betyg"]

    sorterade = sorted(index.values(), key=lambda x: x["co2e"], reverse=True)
    return sorterade, antal_nya


# --- WEBBSIDANS GRÄNSSNITT ---
st.set_page_config(page_title="Topplista: Klimatutsläpp – Villa Oscar", layout="centered")
st.title("Topplista: Högst klimatutsläpp")
st.caption("Campus Karlskrona – Villa Oscar (kg CO₂e, skala A–E)")

try:
    ratter = ladda_data()
except Exception as fel:
    st.error(f"Kunde inte läsa sparad data från GitHub: {fel}")
    st.stop()

# Publik topplista (syns för alla besökare)
if ratter:
    col1, col2 = st.columns([2, 1])
    with col1:
        st.subheader(f"Topplista ({len(ratter)} sparade rätter)")
    with col2:
        visningslage = st.selectbox("Visa", [f"Topp {TOP_ANTAL}", "Alla sparade rätter"])

    df = pd.DataFrame(ratter).sort_values(by="co2e", ascending=False).reset_index(drop=True)
    df.index = df.index + 1

    df_visning = df.head(TOP_ANTAL) if visningslage.startswith("Topp") else df
    tabell = df_visning.rename(
        columns={"ratt": "Rätt", "co2e": "kg CO₂e", "betyg": "Klass", "vecka": "Vecka"}
    )
    st.dataframe(tabell[["Rätt", "kg CO₂e", "Klass", "Vecka"]])
    st.bar_chart(tabell.head(TOP_ANTAL).set_index("Rätt")["kg CO₂e"])
else:
    st.info("Topplistan är tom än så länge. Logga in nedan för att lägga till veckans meny.")

# Administratörsdel (skyddad med lösenord så bara du kan uppdatera)
st.divider()
with st.expander("Admin: Lägg till veckans meny eller redigera listan"):
    kravt_losenord = _admin_losenord()
    inloggad = True
    if kravt_losenord:
        angivet = st.text_input("Admin-lösenord", type="password")
        inloggad = angivet == kravt_losenord
        if angivet and not inloggad:
            st.error("Fel lösenord.")

    if inloggad:
        st.subheader("Importera meny (PDF eller sparad HTML)")
        uppladdad = st.file_uploader(
            "Välj veckans meny-fil",
            type=["pdf", "html", "htm"],
        )

        if uppladdad is not None:
            fil_id = f"{uppladdad.name}-{uppladdad.size}"
            if st.session_state.get("senaste_fil") != fil_id:
                fil_bytes = uppladdad.read()
                if uppladdad.name.lower().endswith(".pdf"):
                    ra_text = extrahera_text_fran_pdf(fil_bytes)
                else:
                    ra_text = extrahera_text_fran_html(fil_bytes)

                vecka = hitta_vecka(ra_text)
                st.session_state["senaste_fil"] = fil_id
                st.session_state["utkast"] = tolka_villa_oscar_meny(ra_text, vecka)

            utkast = st.session_state.get("utkast", [])
            if utkast:
                if all(r["co2e"] == 0.0 for r in utkast):
                    st.info(
                        "Veckans rätter är inlästa! Fyll i kg CO₂e och klass (A–E) "
                        "i tabellen nedan och klicka sedan på Spara."
                    )

                redigerad_df = st.data_editor(
                    pd.DataFrame(utkast),
                    num_rows="dynamic",
                    column_config={
                        "ratt": st.column_config.TextColumn("Rätt", width="large"),
                        "co2e": st.column_config.NumberColumn(
                            "kg CO₂e", min_value=0.0, step=0.1, format="%.2f"
                        ),
                        "betyg": st.column_config.SelectboxColumn(
                            "Klass", options=["-", "A", "B", "C", "D", "E"]
                        ),
                        "vecka": st.column_config.TextColumn("Vecka"),
                    },
                )

                if st.button("Spara nya rätter i topplistan", type="primary"):
                    nya_ratter = redigerad_df.to_dict("records")
                    uppdaterad, antal_nya = sla_ihop_ratter(ratter, nya_ratter)
                    spara_data(uppdaterad)
                    st.success(f"Sparat! Lade till {antal_nya} nya rätter.")
                    st.rerun()

        if ratter:
            st.subheader("Redigera eller ta bort sparade rätter")
            st.caption("Markera en rad till vänster och tryck Delete för att ta bort den.")
            redigera_alla = st.data_editor(
                pd.DataFrame(ratter)[["ratt", "co2e", "betyg", "vecka"]],
                num_rows="dynamic",
                column_config={
                    "ratt": st.column_config.TextColumn("Rätt", width="large"),
                    "co2e": st.column_config.NumberColumn(
                        "kg CO₂e", min_value=0.0, step=0.1, format="%.2f"
                    ),
                    "betyg": st.column_config.SelectboxColumn(
                        "Klass", options=["-", "A", "B", "C", "D", "E"]
                    ),
                    "vecka": st.column_config.TextColumn("Vecka"),
                },
            )
            if st.button("Spara ändringar i befintlig lista"):
                spara_data(rensa_och_validera(redigera_alla.to_dict("records")))
                st.success("Listan är uppdaterad!")
                st.rerun()
