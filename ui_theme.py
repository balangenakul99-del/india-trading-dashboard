import streamlit as st


def apply_theme():
    """Global visual theme for India Trading Desk; presentation only."""
    st.markdown(
        """
        <style>
        :root {
            --idt-bg: #080d16;
            --idt-panel: #101827;
            --idt-panel-soft: #131e2f;
            --idt-border: rgba(148, 163, 184, .16);
            --idt-text: #e8eef8;
            --idt-muted: #91a0b7;
            --idt-green: #21c58e;
            --idt-red: #f16c79;
            --idt-blue: #6ea8fe;
        }
        html, body, [class*="css"] { font-family: 'DM Sans', sans-serif; }
        .stApp {
            background:
              radial-gradient(ellipse at 12% -10%, rgba(42, 91, 151, .18), transparent 34%),
              radial-gradient(ellipse at 100% 0%, rgba(24, 143, 112, .10), transparent 28%),
              var(--idt-bg);
            color: var(--idt-text);
        }
        [data-testid="stHeader"] { background: rgba(8, 13, 22, .82); }
        [data-testid="stToolbar"] { right: 1.5rem; }
        .block-container { max-width: 1500px; padding-top: 1.55rem; padding-bottom: 3rem; }
        h1, h2, h3 { font-family: 'Space Grotesk', sans-serif !important; letter-spacing: -.035em; }
        h1 { font-size: clamp(1.8rem, 3vw, 2.55rem) !important; font-weight: 700 !important; }
        h2 { font-size: 1.55rem !important; font-weight: 650 !important; }
        h3 { font-size: 1.15rem !important; font-weight: 650 !important; }
        p, label, .stCaption { color: var(--idt-muted); }
        [data-testid="stSidebar"] {
            background: linear-gradient(180deg, #0e1726 0%, #0a111d 100%);
            border-right: 1px solid var(--idt-border);
        }
        [data-testid="stSidebar"] > div:first-child { padding-top: 1.4rem; }
        [data-testid="stSidebar"] h1, [data-testid="stSidebar"] h2 {
            font-family: 'Space Grotesk', sans-serif !important;
        }
        [data-testid="stSidebar"] [data-testid="stRadio"] label {
            padding: .48rem .65rem;
            border-radius: 9px;
            transition: background .15s ease;
        }
        [data-testid="stSidebar"] [data-testid="stRadio"] label:hover {
            background: rgba(110, 168, 254, .10);
        }
        [data-testid="stMetric"] {
            background: linear-gradient(145deg, rgba(20, 32, 49, .96), rgba(14, 23, 36, .96));
            border: 1px solid var(--idt-border);
            border-radius: 13px;
            padding: 14px 16px;
            min-height: 104px;
        }
        [data-testid="stMetricLabel"] { color: var(--idt-muted) !important; font-size: .78rem; }
        [data-testid="stMetricValue"] { font-family: 'Space Grotesk', sans-serif; font-size: 1.55rem; }
        [data-testid="stMetricDelta"] { font-size: .78rem; }
        [data-testid="stVerticalBlockBorderWrapper"] {
            border-color: var(--idt-border) !important;
            border-radius: 14px !important;
            background: rgba(16, 24, 39, .52);
        }
        div[data-testid="stTabs"] button {
            border-radius: 9px 9px 0 0;
            font-weight: 600;
        }
        div[data-testid="stTabs"] button[aria-selected="true"] {
            color: var(--idt-green) !important;
            border-bottom-color: var(--idt-green) !important;
        }
        .stButton > button, .stDownloadButton > button, [data-testid="stFormSubmitButton"] > button {
            border-radius: 9px;
            min-height: 2.55rem;
            font-weight: 650;
            border: 1px solid rgba(110, 168, 254, .28);
            transition: transform .12s ease, border-color .12s ease, filter .12s ease;
        }
        .stButton > button:hover, .stDownloadButton > button:hover,
        [data-testid="stFormSubmitButton"] > button:hover {
            border-color: var(--idt-blue);
            transform: translateY(-1px);
            filter: brightness(1.08);
        }
        input, textarea, [data-baseweb="select"] > div {
            border-radius: 9px !important;
        }
        [data-testid="stDataFrame"], [data-testid="stTable"] {
            border: 1px solid var(--idt-border);
            border-radius: 11px;
            overflow: hidden;
        }
        [data-testid="stExpander"] {
            border: 1px solid var(--idt-border);
            border-radius: 11px;
            background: rgba(16, 24, 39, .42);
        }
        [data-testid="stAlert"] { border-radius: 11px; }
        hr { border-color: var(--idt-border); }
        .idt-statusbar {
            display: flex; align-items: center; justify-content: space-between;
            gap: 12px; flex-wrap: wrap; margin: .15rem 0 1.15rem;
            padding: 10px 14px; border: 1px solid var(--idt-border);
            border-radius: 12px; background: rgba(16, 24, 39, .72);
        }
        .idt-brand { color: #e8eef8; font: 700 12px 'Space Grotesk', sans-serif;
            letter-spacing: .13em; text-transform: uppercase; }
        .idt-pill { display: inline-flex; align-items: center; gap: 7px;
            border: 1px solid rgba(33, 197, 142, .25); border-radius: 999px;
            padding: 5px 10px; color: #72e0b8; background: rgba(33, 197, 142, .08);
            font-size: 10px; font-weight: 700; letter-spacing: .08em; }
        .idt-dot { width: 6px; height: 6px; border-radius: 50%; background: var(--idt-green);
            box-shadow: 0 0 10px rgba(33, 197, 142, .7); }
        .idt-muted { color: var(--idt-muted); font-size: 11px; }
        .dashboard-hero {
            padding: 1.05rem 1.25rem 1.15rem;
            margin: .15rem 0 1.25rem;
            border: 1px solid var(--idt-border);
            border-radius: 15px;
            background: linear-gradient(110deg, rgba(27, 48, 75, .72), rgba(16, 24, 39, .42) 68%, rgba(18, 62, 57, .28));
        }
        .dashboard-kicker { color: var(--idt-green); font-size: .68rem; font-weight: 750; letter-spacing: .16em; }
        .dashboard-heading { color: var(--idt-text); font: 700 clamp(1.5rem, 2.8vw, 2.1rem) 'Space Grotesk', sans-serif; letter-spacing: -.04em; margin-top: .35rem; }
        .dashboard-subtitle { color: var(--idt-muted); font-size: .9rem; margin-top: .2rem; }
        .dashboard-hero { padding: 1.25rem 1.35rem; }
        .dashboard-hero-top { display: flex; align-items: center; justify-content: space-between; gap: 1.25rem; flex-wrap: wrap; }
        .dashboard-hero-meta { display: flex; flex-direction: column; align-items: flex-end; gap: .55rem; }
        .dashboard-mode { display: inline-flex; padding: .45rem .7rem; border-radius: 999px;
            border: 1px solid rgba(110, 168, 254, .28); background: rgba(110, 168, 254, .08);
            color: #a9caff; font-size: .66rem; font-weight: 750; letter-spacing: .08em; }
        .dashboard-clock { color: var(--idt-muted); font-size: .76rem; font-variant-numeric: tabular-nums; }
        .dashboard-heading { margin-top: .4rem; }
                @media (max-width: 760px) {
            .block-container { padding: 1rem .85rem 2rem; }
            [data-testid="stMetric"] { padding: 10px 11px; min-height: 90px; }
            [data-testid="stMetricValue"] { font-size: 1.2rem; }
        }
        </style>
        <div class="idt-statusbar">
          <span class="idt-brand">INDIA TRADING DESK <span style="color:#6ea8fe">/</span> MARKET WORKSPACE</span>
          <span class="idt-pill"><span class="idt-dot"></span> PAPER MODE · NO LIVE ORDERS</span>
          <span class="idt-muted">NSE · INDIA · IST</span>
        </div>
        """,
        unsafe_allow_html=True,
    )
