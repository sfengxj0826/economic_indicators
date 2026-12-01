# China Economic Pulse

A Streamlit dashboard monitoring China's economy from **January 2000 onward, where each source has data**. It displays monetary totals in **CNY**, growth/inflation in percentages, and the RMB/USD market spot rate in **CNY per USD**.

The repository needs exactly these three top-level files:

```text
app.py
requirements.txt
README.md
```

Compatible with **Python 3.12**. There are no API keys, AI calls, external backend servers, scheduled refreshes or additional data files to upload.

## Deploy through GitHub and Streamlit

1. Create a new public GitHub repository, for example `china-economic-pulse`.
2. Upload `app.py`, `requirements.txt`, and `README.md` directly to the repository root on the `main` branch. Do not upload the containing folder or name the Python file `app.py.txt`.
3. Sign in to [Streamlit Community Cloud](https://share.streamlit.io/) with your GitHub account.
4. Choose **Create app** and deploy from the repository. Select the `main` branch and **app.py** as the main file.
5. In **Advanced settings**, select **Python 3.12**. Leave **Secrets** empty.
6. Deploy. Open the resulting `https://...streamlit.app` link and click **Refresh data**.
7. Save the public app URL and GitHub repository URL for your submission.

Streamlit runs the Python app on its own servers. Your professor opens the published app link; they do not need Python, this chat or access to your computer. Source access from Streamlit's servers must be tested after deployment: Chinese statistical sites can restrict requests from some networks.

### Local development (optional)

```sh
python -m pip install -r requirements.txt
python -m streamlit run app.py
```

Local installation is not needed for the GitHub/Community Cloud workflow.

## Manual refresh — no automatic updates

- **The first deployment starts empty and waits for you to click Refresh data.** No synthetic or short sample dataset is passed off as complete history.
- The button retrieves data through Python code without AI assistance, updates the charts, and records outcomes for every underlying series.
- Date controls, chart views, data exploration and downloads do **not** retrieve new source data.
- There is no timer, TTL-triggered source refresh, scheduler, background polling or page-load source download.
- The server shares its last saved dataset across visitors. After a successful first load, new visitors can view the saved charts without initiating another retrieval.
- Cloud restarts or redeployments may erase the temporary disk cache. If it is empty again, click Refresh data to reload it.
- A partial or failed refresh preserves each affected series' previous observations and previous successful-retrieval timestamp. It does not advance the last successful **full** refresh time.
- An unchanged dataset can still count as a successful fetch if the source has not released new observations.

The first historical fetch is slower than subsequent UI interactions: it requests several series and historical CPI catalogue slices, covering 2000 through the current year. The source requests use timeouts, limited retrying and a polite interval between NBS requests. Progress is shown while the button's request runs.

## Indicators

| Panel | Monetary total | Growth/rate | Frequency and source |
|---|---|---|---|
| GDP | Nominal individual-quarter GDP in CNY | Official real individual-quarter YoY | Quarterly; NBS GDP accounts |
| Retail sales | Consumer-goods retail sales including catering in CNY | Official nominal comparable-coverage YoY | Monthly, with combined Jan–Feb where applicable; NBS |
| CPI | Not applicable | National all-items consumer-price inflation, YoY | Monthly; NBS |
| Industrial activity | Nominal value added of **all industry** in CNY | Quarterly real all-industry YoY; separate monthly above-designated-size real growth | Quarterly and monthly; NBS |
| Merchandise exports | **Estimated CNY equivalent** of official USD merchandise exports | Computed nominal YoY of that CNY-equivalent series | Monthly; Customs via NBS, with Fed/FRED EXCHUS |
| RMB/USD | Not applicable | CNY per USD market spot rate | Daily observations, normally published weekly; Federal Reserve H.10 via FRED DEXCHUS |

There are six panels and eleven displayed underlying series. Charts provide amount, growth and both views where appropriate, plus a separately labeled monthly industrial-growth view. The two-axis **Both** view labels the CNY-trillion and percentage axes separately.

### Important: CNY export conversion

The verified NBS long-history monthly merchandise export catalogue supplies USD-denominated amounts. To keep the dashboard in CNY from 2000 onward, the app converts them using the **same month's average CNY per USD** from the Federal Reserve:

```text
USD billion = NBS source value in thousand USD / 1,000,000
Estimated CNY billion = USD billion × monthly average CNY per USD
CNY-equivalent YoY = 100 × (CNY equivalent / same-month-prior-year CNY equivalent − 1)
```

**These amounts and growth rates are not Customs' directly published CNY series.** Customs uses prescribed statistical conversion procedures, so the converted figures can differ from official CNY totals. The app labels the figures as **estimated CNY equivalents** throughout. No economic monetary total is displayed in USD. The monthly FX rate used in each conversion is included in the CSV for your verification.

The app retrieves 1999 export/FX inputs only to calculate YoY export growth in 2000; the displayed/exported sample remains 2000 onward. It compares exact calendar months, so missing observations do not turn a twelve-row shift into a false annual comparison. Missing FX inputs produce a reported export refresh failure instead of an incomplete success or a hidden USD substitution.

## Official sources

- [NBS National Data](https://data.stats.gov.cn/): official quarterly GDP and industrial value-added accounts, retail sales, CPI and monthly industrial growth; Customs merchandise export data are republished here.
- [NBS releases](https://www.stats.gov.cn/english/PressRelease/): original release pages for manual checking.
- [General Administration of Customs](https://english.customs.gov.cn/): original producer of merchandise export statistics.
- [Federal Reserve DEXCHUS via FRED](https://fred.stlouisfed.org/series/DEXCHUS): daily market spot CNY per USD, not the PBOC central parity fixing.
- [Federal Reserve EXCHUS via FRED](https://fred.stlouisfed.org/series/EXCHUS): monthly average daily CNY per USD, used for CNY export equivalents.

NBS catalogue and indicator metadata were read through the live official website interface during preparation. The app rechecks indicator names and units on retrieval; it does not silently accept cumulative GDP, USD totals as CNY, a sector subdivision as all industry, or a different CPI definition.

The NBS website interfaces are not a guaranteed stable public API. If the site changes, an access challenge appears, or the hosting network is blocked, the app reports the error. TLS certificate validation is not disabled. No third-party commercial economic data provider is used as an undisclosed fallback.

## Economic definitions and transformations

- **CNY totals:** NBS values in 亿元 (100 million yuan) are divided by 10 to store CNY billion. Charts and headline totals display CNY trillion.
- **GDP:** current-price monetary totals and real growth are separate measures. Growth uses the official constant-price index, previous-year quarter = 100, minus 100. It is not calculated from nominal totals.
- **Industry:** quarterly amounts and growth cover all industry. Monthly production growth covers firms above the designated size. The size threshold changed in 2011; source notes are retained. Value added is not gross output or factory sales.
- **CPI:** the national headline index with the same month last year set to 100 is transformed to inflation by subtracting 100. Classification/basket revisions are documented in the source notes; category-level index levels are not spliced into a manufactured CPI series.
- **Retail sales:** the nominal total includes goods and catering but not all services/household consumption. Official comparable growth is used because revisions and coverage changes may prevent a simple ratio of previously released totals from reproducing it.
- **Combined reporting:** if both individual January and February retail amounts are absent, February cumulative values can be represented explicitly as **Jan–Feb**. They are not divided into fabricated months. The analogous combined industrial-growth observation is labeled explicitly. Other cumulative values are not treated as monthly values.
- **FX:** an increase in CNY per USD means RMB depreciation. Non-trading dates/missing quotes are omitted rather than filled with zero. Daily observation frequency differs from weekly release frequency.
- **Coverage:** the app requests data from 2000 onward, but a series can start later or have gaps. Actual first and last observations and saved counts are shown. Early history is never invented. All supplied dates are observation dates; last-retrieval timestamps are separate and explicitly UTC.
- **Charts:** headline values always show the latest available observation; date controls filter the plotted sample and selected-data CSV. Missing monthly/quarterly intervals break chart lines. Nominal total charts can exhibit seasonality.

## Downloads and verification

The CSV contains observations and their units, frequency, producer, provider, source URL, indicator/catalogue metadata, transformations, conversion FX rate where relevant, and per-series retrieval timestamps. It follows the selected dates. A separate JSON download includes the entire saved dataset, source notes and refresh history.

You will perform the independent comparison against official source observations yourself. The app exposes links and metadata for that purpose; it does not manufacture a source-verification report.

## Submission checklist

For the current China-monitoring assignment, provide the published Streamlit URL, GitHub repository URL, the prompt/model/date record, a dashboard example, and the data checks/evidence your instructor requires. Download CSV/JSON records from the app as needed. The attached RER homework supplies the GitHub/Streamlit publishing workflow; this project does not calculate real exchange rates between two countries.

**Manual-only choice:** no scheduled refresh is included, as requested. The separate scheduling requirement in the original China-monitoring assignment would remain unmet unless the instructor accepts manual refresh.

## Prompt and creation record

- Coding assistant: ChatGPT / Codex. An exact model variant was not exposed in this session.
- Prepared: November 30, 2026, America/Chicago.
- Consolidated build instruction (preserving the user's stated requirements):

> Rebuild the China economic dashboard as a Streamlit app that can be stored in GitHub and published through Streamlit Community Cloud. Supply README.md, app.py and requirements.txt at the repository root for Python 3.12. Monitor real GDP growth, retail sales, CPI inflation, industrial production, merchandise exports and RMB/USD exchange rates. Show monetary totals and growth where applicable; use quarterly all-industry monetary totals and distinguish the monthly industrial-growth series. Report all monetary totals in CNY. Use data from 2000 onward where available. Include a manual Refresh data button that retrieves official data through code without AI. Do not add scheduled refreshes. Keep the previous dashboard's general design, source links, observation dates, separate retrieval timestamps and downloadable data. The user will verify source observations independently.

## Build status

Python syntax validation and **34 offline tests passed**, covering source-schema fixtures, CNY conversions, CPI index conversion, exact calendar-month YoY, combined January–February reporting, manual-only retrieval, concurrency, cache persistence and preservation of data after failed refreshes. These tests do not independently verify official observation values. In the preparation environment, package installation and direct code-level data downloads are network-restricted. Therefore **a successful end-to-end Streamlit fetch and public deployment have not yet been verified**. Live NBS metadata access was verified through the browser, which is not the same as verifying the hosted Python data path. Test the Refresh button after deployment and inspect its actual outcomes before describing all data connections as operational.
