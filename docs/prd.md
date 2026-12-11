# PRD — Personalized Spotify Listening Normalization
**Version 2.0**

## 1. Background

Annual music listening retrospectives introduce an inherent temporal bias against newly discovered music. A track discovered in January has substantially more opportunity to accumulate plays than an equally compelling track discovered in October

Conventional linear annualization does not adequately address this problem because listening frequency is unlikely to be constant over the lifecycle of a track. Newly discovered music may experience an initial period of intense listening, followed by declining interest and, in some cases, sustained listening at a lower frequency

Given seven years of historical Spotify listening data, we should be able to empirically determine the listener's characteristic listening lifecycle and use it to normalize annual listening statistics

Rather than imposing a universal model of music consumption, the methodology should derive its parameters from the individual's historical listening behavior

## 2. Objectives

Develop a personalized statistical model that estimates the number of trackplays a newly discovered track would accumulate over its first 365 days, based on its observed listening history

The model shall:

- Correct for temporal exposure bias
- Derive its parameters exclusively from the listener's historical behavior
- Quantify the relationship between track age and cumulative trackplays
- Generalize to previously unseen tracks
- Maximize the inclusion of late-year discoveries
- Produce more equitable annual rankings of newly discovered music
- Quantify the uncertainty associated with predictions
- Preserve actual listening statistics independently of normalized statistics

The primary objective is ranking accuracy rather than absolute predictive accuracy

A secondary objective is to characterize the listener's music consumption behavior, including the rate at which interest in newly discovered music decays and the extent to which new discoveries become established listening preferences

## 3. Data inputs

### 3.1 Source

The pipeline shall ingest one or more JSON files from Spotify's Extended Streaming History export, covering approximately seven years of listening activity

Spotify provides individual streaming records rather than aggregated trackplay counts. All analytical metrics shall therefore be derived from the underlying playback events

The accompanying `ReadMeFirst_ExtendedStreamingHistory.pdf`, specifically the English documentation on pages 3–5, shall serve as the initial source data dictionary

No Spotify API access or external music metadata shall be required for the initial implementation

### 3.2 Source schema

| Spotify field | Description | Analytical purpose |
|---|---|---|
| `ts` | Playback termination timestamp in UTC | Temporal attribution |
| `ms_played` | Playback duration in milliseconds | Trackplay qualification and listening duration |
| `spotify_track_uri` | Spotify track identifier | Primary track identity |
| `master_metadata_track_name` | Track name | Track identification |
| `master_metadata_album_artist_name` | Artist name | Artist identification |
| `master_metadata_album_album_name` | Album name | Album identification |
| `reason_start` | Playback initiation reason | Behavioral analysis |
| `reason_end` | Playback termination reason | Behavioral analysis |
| `skipped` | Playback skip indicator | Behavioral analysis |
| `shuffle` | Shuffle mode indicator | Behavioral analysis |
| `offline` | Offline playback indicator | Data quality and temporal analysis |
| `offline_timestamp` | Timestamp associated with offline mode | Offline event investigation |
| `incognito_mode` | Private session indicator | Optional listening segmentation |
| `conn_country` | Connection country | Optional geographic analysis |
| `platform` | Playback platform | Optional platform analysis |
| `episode_name` | Podcast episode name | Non-music content identification |
| `episode_show_name` | Podcast show name | Non-music content identification |
| `spotify_episode_uri` | Podcast episode identifier | Non-music content exclusion |
| `username` | Account username | Not required for analysis |
| `ip_addr_decrypted` | Logged IP address | Excluded from analytical products |
| `user_agent_decrypted` | Playback user agent | Not required for core analysis |

Historical exports may contain variations in field names, available fields, data types, and nullability. The ingestion process shall profile and validate the actual schema before processing

### 3.3 Data ingestion and preparation

The pipeline shall:

1. Identify all compatible Spotify streaming history JSON files in the configured input directory
2. Consolidate records into a single event-level dataset
3. Standardize historical schema variations
4. Validate timestamps, playback durations, and track identifiers
5. Identify and remove confirmed duplicate records from overlapping exports
6. Preserve legitimate repeated playback events
7. Identify missing or malformed records
8. Separate music playback from podcasts, audiobooks, and other non-music content where identifiable
9. Identify potential gaps in historical data coverage
10. Remove unnecessary personal and network-identifying information from analytical products
11. Preserve the original input files without modification

The pipeline shall generate an ingestion report documenting the number of records accepted, rejected, deduplicated, and excluded, together with the reasons for exclusion

Records with missing metadata shall not automatically be excluded if a valid track identifier and playback duration remain available

### 3.4 Timestamp handling

Spotify's `ts` field represents the time at which playback stopped, rather than the time at which playback began

The pipeline shall retain the following temporal fields:

| Derived field | Definition |
|---|---|
| `playback_end_utc` | Original playback termination timestamp |
| `playback_start_estimated_utc` | Playback termination timestamp less playback duration |
| `playback_end_local` | Playback termination timestamp converted to the configured reporting timezone |
| `reporting_date` | Calendar date of the localized playback termination timestamp |
| `reporting_year` | Calendar year of the localized playback termination timestamp |

Estimated playback start timestamps shall be treated as approximations, since the source data does not explicitly describe pauses, interruptions, or the complete playback timeline

Calendar-year attribution shall use the recorded playback termination timestamp

Track lifecycle calculations shall use elapsed time between UTC timestamps to avoid discontinuities associated with daylight saving time or changes in geographic location

The `offline_timestamp` field shall be retained and investigated for potential temporal discrepancies. It shall not automatically replace the primary timestamp without empirical evidence supporting such a transformation

### 3.5 Track identity

The primary track identifier shall be `spotify_track_uri`

A Spotify URI uniquely identifies a Spotify track resource but does not necessarily uniquely identify an underlying musical recording across different releases

Potential duplicate recordings may arise from:

- Single releases subsequently included on albums
- Deluxe or expanded album releases
- Compilation albums
- Remastered releases
- Regional catalog differences
- Tracks removed and subsequently relisted on Spotify

The pipeline shall identify potential duplicate recordings using track names, artist names, album information, and available playback characteristics

Potential duplicates shall be classified as candidates for reconciliation rather than automatically consolidated

Live performances, acoustic versions, remixes, alternate recordings, and materially different versions shall remain distinct unless explicitly reconciled

The pipeline shall support a persistent, user-reviewable track identity mapping that associates multiple Spotify URIs with a canonical track identifier

Where tracks are reconciled, all historical playback events shall be consolidated before calculating discovery dates, trackplays, listening duration, or model inputs

The pipeline shall retain the original Spotify URI for every playback event

## 4. Metric definitions

### 4.1 Playback event

A playback event is an individual valid music streaming record contained in the Spotify export

A playback event does not necessarily constitute a trackplay

### 4.2 Trackplay

A trackplay is an individual playback event for which:

`ms_played > 30000`

The following rules apply:

- Playback events of 30 seconds or less do not constitute trackplays
- Playback events exceeding 30 seconds constitute trackplays regardless of playback termination reason
- Skipped tracks qualify if the playback duration exceeds the threshold
- Repeated qualifying playback events count independently
- Trackplays are not weighted by playback duration
- Multiple sub-threshold playback events are not consolidated into a single trackplay
- Non-music playback events are excluded

The minimum qualifying playback duration shall be configurable, with 30,000 milliseconds as the default

### 4.3 Total listening duration

Total listening duration is the sum of `ms_played` across all valid music playback events within the relevant observation window

Unlike trackplay count, total listening duration shall include playback events that do not exceed the minimum trackplay threshold

Qualified listening duration shall be retained as a separate metric, representing the sum of playback duration across qualifying trackplays only

### 4.4 Derived metrics

| Metric | Definition |
|---|---|
| Playback events | Count of valid music playback records |
| Trackplays | Count of playback events exceeding 30,000 milliseconds |
| Total milliseconds played | Sum of duration across all valid playback events |
| Qualified milliseconds played | Sum of duration across qualifying trackplays |
| Average trackplay duration | Qualified milliseconds divided by trackplays |
| Qualification rate | Trackplays divided by playback events |
| Skip rate | Skipped events divided by events with known skip status |
| First exposure | Earliest positive-duration playback event |
| Discovery date | Earliest qualifying trackplay |
| Distinct listening days | Number of calendar days containing a qualifying trackplay |
| Inter-play interval | Elapsed time between consecutive qualifying trackplays |
| Days since last play | Elapsed time since the most recent qualifying trackplay |

Missing behavioral indicators shall be treated as unknown rather than automatically interpreted as false

### 4.5 Ranking methodology

Trackplay count shall constitute the primary ranking metric

Total milliseconds played shall constitute the secondary ranking metric and shall only affect the relative ordering of tracks with equal primary scores

| Priority | Raw rankings | Normalized rankings |
|---|---|---|
| Primary | Actual trackplays | Projected first-year trackplays |
| Secondary | Actual total milliseconds played | Projected first-year milliseconds played |
| Tertiary | Canonical track identifier | Canonical track identifier |

The raw ranking methodology is equivalent to:

```sql
ORDER BY
    trackplays DESC,
    total_ms_played DESC,
    canonical_track_id ASC
```

Normalized rankings shall use the unrounded projected values. Rounding shall only be applied for presentation

Listening duration shall not be incorporated into a weighted composite score

The duration normalization model shall be independently derived and validated rather than assuming that trackplay normalization coefficients are equally applicable to listening duration

### 4.6 Threshold sensitivity

The pipeline should evaluate whether alternative trackplay thresholds materially change the observed listening lifecycle or annual rankings

Candidate thresholds may include 15, 30, and 60 seconds

The default production definition shall remain 30 seconds unless explicitly changed

## 5. Track discovery and lifecycle

### 5.1 First exposure versus discovery

The pipeline shall distinguish between first exposure and discovery

First exposure represents the earliest positive-duration playback event associated with a track

Discovery represents the earliest playback event satisfying the trackplay qualification threshold

For example, a track played for five seconds in 2021 and subsequently played for three minutes in 2025 would have a first exposure date in 2021 and a discovery date in 2025

The discovery date shall be used for lifecycle modeling

Once established, the discovery date shall remain fixed regardless of subsequent periods of inactivity or rediscovery

### 5.2 Temporal dimensions

Each track shall have three independent temporal dimensions:

| Dimension | Definition |
|---|---|
| Calendar time | Actual timestamp of a playback event |
| Track age | Elapsed time since the first qualifying trackplay |
| Reporting cohort | Annual retrospective to which the discovery is assigned |

Track age shall begin at zero at the timestamp of discovery

The first day of a track's lifecycle shall represent the first 24 hours following discovery

A complete first-year observation shall consist of 365 consecutive days beginning at discovery, irrespective of calendar year or leap year

The first-year observation window shall be represented as a half-open interval beginning at discovery and ending immediately before the 365-day anniversary

The discovery trackplay itself shall be included in the observation window

### 5.3 Discovery cutoff

Each annual reporting cohort shall have a discovery eligibility cutoff between December 15 and January 1

December 15 shall represent the earliest permissible cutoff

Tracks discovered on or after the selected cutoff shall be assigned to the following reporting year's discovery cohort

The objective is to include as many late-year discoveries as possible while maintaining statistically meaningful predictions

For example, assuming a December 20 cutoff:

| Discovery date | Reporting cohort |
|---|---|
| December 19, 2025 | 2025 |
| December 20, 2025 | 2026 |
| January 1, 2026 | 2026 |
| December 19, 2026 | 2026 |
| December 20, 2026 | 2027 |

The discovery reporting period and listening observation period shall remain independent

All listening events through December 31 shall contribute to raw annual statistics, including playback events associated with tracks assigned to the subsequent discovery cohort

The cutoff shall not truncate historical listening data or affect lifecycle model training

### 5.4 Carried-forward discoveries

Tracks assigned to the subsequent reporting cohort shall retain:

- Actual discovery timestamp
- Actual first exposure timestamp
- All associated playback events
- Original track lifecycle
- Negative calendar offsets relative to January 1 of the assigned reporting year

A track discovered on December 20, 2026, and assigned to the 2027 cohort shall have a discovery offset of −12 calendar days relative to January 1, 2027

Its track age shall nevertheless begin at zero on December 20, 2026

December playback events shall be included in the track's first-year lifecycle calculations, including normalized rankings in the subsequent reporting year

The observation window shall be capped at 365 days of track age. Carried-forward tracks shall not accumulate additional first-year trackplays beyond this limit

## 6. Historical data partitioning

Assuming the available dataset spans 2020–2026:

| Period | Purpose |
|---|---|
| 2020–2022 | Historical washout |
| 2023–2024 | Model development and training |
| 2025 | Independent out-of-sample validation |
| 2026 | Production application |

The actual partition boundaries shall be configurable and validated against available data coverage

### 6.1 Washout period

The first three years shall primarily establish which tracks were already known to the listener

Tracks whose first qualifying trackplay occurred during this period shall be excluded from new-track model training

All washout-period records shall remain available for track identity reconciliation and historical listening analysis

The washout period reduces, but does not eliminate, the risk of falsely identifying previously known music as newly discovered

Tracks previously encountered outside Spotify cannot be reliably identified from the available data

### 6.2 Development and training period

Tracks discovered during 2023 and 2024 shall form the primary model development dataset

Each training track must have 365 days of subsequent listening history available, including playback events occurring outside its discovery year

Tracks with few subsequent trackplays shall remain in the dataset. Excluding these tracks would introduce survivorship bias toward successful discoveries

Tracks discovered on or after December 15, 2024, shall be reserved from model development to prevent contamination of the independent 2025 reporting-cohort validation across candidate cutoff dates

Model selection, parameter tuning, regularization, feature selection, and cutoff optimization shall use internal development splits

Internal validation should preferentially preserve chronological ordering rather than randomly splitting individual playback events

### 6.3 Independent validation period

Tracks discovered during 2025 shall constitute the principal independent test dataset

The test dataset shall also include reserved late-2024 discoveries where applicable to the selected reporting cutoff

No test track shall contribute to:

- Model parameter estimation
- Functional form selection
- Feature selection
- Regularization tuning
- Cutoff optimization
- Prediction interval calibration

The independent test shall be finalized once complete first-year outcomes are available for the eligible tracks

### 6.4 Production period

Once the complete 2026 listening history is available, the validated model shall be applied to the eligible 2026 discovery cohort

The production model may subsequently be refitted using eligible historical validation tracks, provided:

- Original independent validation results are preserved
- The model architecture and selection methodology remain fixed
- No track belonging to the 2026 production cohort is included in the refitting dataset
- No information unavailable at the production observation cutoff is used

## 7. Exploratory data analysis

Before selecting a mathematical model, the pipeline shall characterize the empirical distribution of historical listening behavior

### 7.1 Track lifecycle construction

For each eligible track, construct:

- Daily playback event count
- Daily trackplay count
- Daily listening duration
- Cumulative trackplays
- Cumulative listening duration
- Cumulative proportion of first-year trackplays
- Cumulative proportion of first-year listening duration
- Number of distinct listening days
- Time between trackplays
- Time since the most recent trackplay
- Playback qualification rate
- Skip rate
- Playback initiation and termination characteristics

Days without playback events shall be explicitly represented as zero-play days where data coverage is established

Unobserved future days shall not be represented as zero-play days

### 7.2 Empirical listening curves

Calculate the distribution of cumulative first-year trackplays and listening duration at the following observation intervals:

- 1 day
- 3 days
- 7 days
- 14 days
- 21 days
- 30 days
- 60 days
- 90 days
- 180 days
- 270 days
- 365 days

Produce both track-weighted and play-weighted aggregate curves

Track-weighted curves shall characterize the typical discovered track, while play-weighted curves shall characterize the listening lifecycle associated with the majority of actual listening activity

Equivalent duration-weighted curves shall be calculated independently

The analysis shall identify:

- Mean and median cumulative listening curves
- Interquartile ranges
- Relevant distribution percentiles
- Variation between discovery cohorts
- Variation by first-year popularity
- Variation by initial listening intensity

### 7.3 Behavioral characteristics

The analysis should determine whether listening behavior exhibits distinct phases:

1. Discovery — initial accumulation of interest
2. Decay — declining listening frequency as novelty diminishes
3. Persistence — residual listening frequency associated with established musical preferences

The existence of these phases shall be established empirically rather than assumed

Additional characteristics may include:

- Time required to accumulate 25%, 50%, 75%, and 90% of first-year trackplays
- Time required for initial listening frequency to decline by 50%, where a meaningful decay phase exists
- Probability of subsequent listening after extended inactivity
- Concentration of listening within individual days or sessions
- Changes in novelty-seeking behavior across years

### 7.4 Behavioral metadata

The available Spotify metadata shall be investigated for potential predictive relationships

| Feature | Potential analytical value |
|---|---|
| `reason_start` | Playback initiation behavior |
| `reason_end` | Playback termination behavior |
| `skipped` | Potential disengagement |
| `shuffle` | Potential distinction between deliberate and incidental listening |
| Average playback duration | Depth of engagement |
| Qualification rate | Conversion of playback events into meaningful listening |
| Distinct listening days | Persistence of interest |
| Inter-play intervals | Temporal concentration and decay |
| Offline playback | Potential contextual differences |

These features shall be treated as behavioral proxies rather than definitive measures of listener intent

The pipeline shall profile the actual categorical values present in the JSON files rather than relying on a predefined exhaustive list of playback initiation or termination reasons

## 8. Model development

### 8.1 Candidate functional forms

Evaluate multiple functional forms describing cumulative listening behavior

| Model | Functional form |
|---|---|
| Linear | N(t) = at |
| Logarithmic | N(t) = a ln(1 + bt) |
| Power law | N(t) = atᵇ |
| Exponential saturation | N(t) = a(1 − e⁻ᵇᵗ) |
| Hybrid exponential-linear | N(t) = a(1 − e⁻ᵇᵗ) + ct |
| Empirical | Historical cumulative listening distribution |

Where:

- N(t) represents cumulative trackplays
- t represents elapsed observation time
- a represents listening magnitude
- b represents a model-specific shape or decay parameter
- c represents residual listening frequency

The hybrid exponential-linear model is an initial hypothesis rather than a predetermined model selection

The fitted models shall produce nonnegative, nondecreasing cumulative listening curves

The initial discovery trackplay creates a discontinuity at the beginning of the observed lifecycle. Model fitting shall account for this through appropriate observation intervals, an initial-value adjustment, or an equivalent method

### 8.2 Trackplay normalization

The selected cumulative listening curve shall be normalized such that:

F(365) = 1

Where F(t) represents the expected proportion of first-year trackplays accumulated by track age t

The baseline estimator shall be:

Projected first-year trackplays = Observed trackplays / F(t)

The associated normalization multiplier shall be:

M(t) = 1 / F(t)

The model shall produce daily normalization multipliers for observation periods between 1 and 365 days

Partial-day observation windows shall be supported where sufficient predictive evidence exists. The model shall not permit undefined or unbounded multipliers at zero elapsed time

For tracks with at least 365 days of available history, the actual first-year trackplay count shall replace the projected value

### 8.3 Listening duration normalization

A separate cumulative listening duration function shall be derived:

G(365) = 1

Where G(t) represents the expected proportion of first-year listening duration accumulated by track age t

The baseline duration estimator shall be:

Projected first-year milliseconds played = Observed milliseconds played / G(t)

The duration model shall include all valid playback events occurring within the first-year lifecycle window, including events that do not qualify as trackplays

Events occurring before the qualifying discovery timestamp shall not contribute to first-year lifecycle metrics, although they shall remain available for calendar-year statistics and first-exposure analysis

For fully observed tracks, actual first-year listening duration shall replace the projected value

### 8.4 Enhanced predictive models

If a universal listening curve demonstrates insufficient predictive accuracy, evaluate conditional models incorporating additional behavioral characteristics

Potential independent variables include:

- Observed trackplays
- Observed listening duration
- Track age
- Trackplays during the first 7, 14, and 30 days, where observable
- Number of distinct listening days
- Time since the most recent trackplay
- Recent listening frequency relative to earlier listening frequency
- Concentration of trackplays within individual listening sessions
- Average trackplay duration
- Playback qualification rate
- Skip rate
- Playback initiation and termination characteristics
- Time between first exposure and discovery

Only information available at the prediction timestamp may be used

Enhanced models may directly predict remaining first-year trackplays rather than estimate them through a universal normalization multiplier

Where applicable:

Projected first-year trackplays = Observed trackplays + Expected remaining trackplays

Predicted remaining trackplays shall be nonnegative

Behavioral segmentation may be evaluated to identify distinct listening archetypes:

- Short-lived infatuations
- Gradually developing interests
- Persistent library staples
- Passing interests
- Periodically rediscovered tracks

Behavioral segmentation shall only be introduced if it materially improves predictive performance on unseen tracks

A track's eventual first-year popularity or retrospectively assigned behavioral archetype shall not be used as an input to its earlier prediction

### 8.5 Regularization

Short observation windows may produce disproportionately large normalization multipliers, particularly for tracks played repeatedly within a single session

The pipeline shall evaluate regularization methods that moderate extreme predictions when insufficient evidence exists to support them

Potential methods include:

- Empirical Bayesian shrinkage
- Conditional historical averages
- Observation-age-dependent regularization
- Count regression models
- Historically calibrated constraints on predicted remaining trackplays

Regularization shall be derived from historical prediction errors rather than arbitrary maximum trackplay counts

### 8.6 Prediction uncertainty

The pipeline shall produce uncertainty estimates for projected first-year trackplays and listening duration

Prediction intervals shall reflect, where supported by the data:

- Observation-window length
- Initial listening intensity
- Historical variability between tracks
- Model residuals
- Availability of predictive behavioral characteristics

Prediction intervals shall be calibrated using development data and evaluated against independent validation outcomes

A configurable confidence level shall be supported, with 90% as the initial default

Fully observed first-year outcomes shall be identified as actual measurements rather than predictions

## 9. Model validation

### 9.1 Simulated observation windows

Artificially truncate the listening history of each eligible validation track at multiple points in its first-year lifecycle

Evaluate daily observation windows from 1 through 30 days, followed by longer observation intervals through 365 days

At each interval:

1. Calculate observed qualifying trackplays
2. Calculate observed listening duration
3. Construct available predictive features
4. Generate first-year trackplay and duration predictions
5. Compare predicted values against actual first-year outcomes
6. Calculate absolute and relative prediction errors
7. Evaluate predicted rankings
8. Evaluate prediction interval coverage

No event occurring after the simulated prediction timestamp shall be included in the model inputs

### 9.2 Evaluation metrics

| Metric | Purpose |
|---|---|
| Mean absolute error | Absolute predictive accuracy |
| Root mean squared error | Sensitivity to large prediction errors |
| Median absolute error | Typical predictive error |
| Mean signed error | Systematic overprediction or underprediction |
| Spearman rank correlation | Overall ranking accuracy |
| Kendall rank correlation | Pairwise ranking consistency |
| Top-10 overlap | Accuracy of highest-ranked discoveries |
| Top-25 overlap | Accuracy of prominent discoveries |
| Top-100 overlap | Broader ranking accuracy |
| Rank displacement error | Accuracy of individual track placement |
| Prediction interval coverage | Reliability of uncertainty estimates |
| Prediction interval width | Precision of uncertainty estimates |

Rank-based metrics shall take precedence over absolute trackplay prediction metrics during model selection

Results shall be segmented by observation-window length and initial listening intensity to identify systematic model failures

### 9.3 Baseline comparisons

The selected methodology shall be compared against:

1. Unadjusted observed trackplays
2. Conventional linear annualization
3. Empirical universal normalization
4. Candidate parametric normalization models
5. Enhanced conditional models, where applicable

Linear annualization shall be calculated as:

Projected first-year trackplays = Observed trackplays × 365 / Observed days

The primary objective is to outperform unadjusted and linear annualization rankings

Where multiple models produce comparable results, preference shall be given to the simpler and more interpretable model

### 9.4 Annual retrospective simulation

Reconstruct the 2025 annual discovery retrospective as it would have appeared using listening events available through December 31, 2025

Model fitting for this simulation shall not use information unavailable at that historical reporting cutoff

Compare:

- Raw calendar-year rankings
- Raw observed first-year rankings
- Linear annualized rankings
- Personalized normalized rankings
- Actual first-year rankings established retrospectively using subsequent listening history

The actual first-year ranking shall constitute the reference outcome

This shall serve as the principal end-to-end validation of the methodology

The simulation shall use the discovery cutoff, model architecture, and evaluation criteria established during development

### 9.5 Temporal bias assessment

Beyond overall predictive accuracy, the validation process shall determine whether the normalization methodology actually reduces discovery-date bias

Evaluate:

- Prediction residuals as a function of discovery month
- Prediction residuals as a function of track age
- Representation of each discovery month within predicted top-N rankings
- Representation of each discovery month within actual first-year top-N rankings
- Systematic overprediction of recently discovered tracks
- Systematic underprediction of earlier discoveries

The selected model should reduce the relationship between prediction error and discovery date without introducing a systematic preference for recently discovered music

## 10. Discovery cutoff optimization

### 10.1 Objective

The discovery cutoff shall maximize the inclusion of late-year discoveries while maintaining acceptable predictive reliability

December 15 shall represent the earliest permissible cutoff, rather than the predetermined cutoff

Candidate dates shall include every calendar day from December 15 through January 1, where January 1 represents no deferral of calendar-year discoveries

### 10.2 Candidate evaluation

For each candidate cutoff, evaluate:

- Minimum available observation window
- Number and proportion of annual discoveries included
- Number and proportion of trackplays associated with deferred discoveries
- Expected prediction error
- Overall ranking accuracy
- Top-N ranking accuracy
- Prediction interval coverage and width
- Systematic inflation of recently discovered tracks

Candidate cutoffs shall be compared using:

1. Their complete respective reporting cohorts
2. Common eligible tracks across candidate cohorts
3. Tracks near the candidate cutoff dates

This shall distinguish genuine improvements in predictive reliability from apparent improvements resulting merely from excluding difficult-to-predict tracks

### 10.3 Cutoff selection

The latest candidate cutoff satisfying the established accuracy requirements shall be selected

Accuracy tolerances shall be established using development data before independent validation

The discovery cutoff shall be treated as a versioned model parameter

If no permissible cutoff satisfies the accuracy requirements, the pipeline shall report this limitation rather than silently moving the cutoff earlier than December 15

The production report may still present uncertain late-year predictions, provided their limitations are explicitly identified

## 11. Data products

### Product 1 — Processed listening dataset

A consolidated, cleaned, event-level dataset

Required fields:

- Original Spotify track URI
- Canonical track identifier
- Track name
- Artist
- Album
- Playback termination timestamp in UTC
- Estimated playback initiation timestamp
- Local reporting date
- Playback duration
- Qualifying trackplay indicator
- First exposure timestamp
- Discovery timestamp
- Track age
- Playback initiation reason
- Playback termination reason
- Skip indicator
- Shuffle indicator
- Offline indicator
- Offline timestamp
- Private session indicator
- Source file reference

The dataset shall preserve event-level granularity

Outputs: CSV and Parquet

### Product 2 — Data quality and track identity report

A report documenting ingestion quality and potential recording identity issues

Include:

- Input file inventory
- Date coverage
- Historical schema variations
- Missing field distributions
- Invalid and excluded records
- Duplicate playback records
- Missing track identifiers
- Potential data coverage gaps
- Offline timestamp discrepancies
- Playback initiation and termination reason distributions
- Potential duplicate recordings
- Confirmed canonical track mappings
- Impact of track reconciliation on discovery dates and aggregate trackplays

The product shall include a persistent track identity mapping that can be reviewed and modified before subsequent pipeline executions

Outputs: Interactive HTML report, CSV, and JSON

### Product 3 — Track lifecycle dataset

A longitudinal dataset containing one record per track per observed lifecycle day

Required fields:

- Canonical track identifier
- First exposure timestamp
- Discovery timestamp
- Track age
- Daily playback events
- Daily trackplays
- Daily listening duration
- Cumulative trackplays
- Cumulative listening duration
- Cumulative distinct listening days
- Days since most recent trackplay
- First-year trackplay count, where fully observable
- First-year listening duration, where fully observable
- Proportion of first-year trackplays accumulated
- Proportion of first-year listening duration accumulated
- Observation completeness indicator
- Dataset partition

Actual first-year outcomes shall remain isolated from prediction-time feature datasets to prevent inadvertent information leakage

Outputs: Parquet

### Product 4 — Personalized listening model

A serialized, reproducible representation of the selected normalization methodology

Include:

- Trackplay model type
- Listening duration model type
- Fitted parameters
- Cumulative listening functions
- Daily trackplay normalization multipliers
- Daily listening duration normalization multipliers
- Feature definitions
- Regularization methodology
- Prediction interval methodology
- Training dataset period
- Training dataset size
- Model version
- Trackplay qualification threshold
- Selected discovery cutoff
- Reporting timezone
- Validation performance

A human-readable model specification shall accompany any serialized model artifact

Outputs: JSON, CSV, and serialized model artifacts where applicable

### Product 5 — Listening behavior report

An exploratory analysis of the listener's historical music consumption patterns

Include:

- Individual track lifecycle curves
- Track-weighted cumulative listening curves
- Play-weighted cumulative listening curves
- Duration-weighted cumulative listening curves
- Daily listening frequency as a function of track age
- Daily listening duration as a function of track age
- Distributions of time required to accumulate 25%, 50%, 75%, and 90% of first-year trackplays
- Listening decay characteristics
- Long-term track retention
- First exposure versus discovery characteristics
- Historical changes in listening behavior
- Relationship between initial listening intensity and long-term popularity
- Behavioral archetypes, where statistically supported
- Comparison of candidate mathematical functional forms

The report shall differentiate empirical findings from fitted model assumptions

Outputs: Interactive HTML report and supporting CSV files

### Product 6 — Model validation report

An independent assessment of predictive performance against historical listening data

Include:

- Actual versus predicted first-year trackplays
- Actual versus predicted first-year listening duration
- Prediction error by observation-window length
- Prediction error by discovery month
- Rank correlation by observation-window length
- Top-N ranking accuracy
- Predicted versus actual top-ranked tracks
- Comparison against unadjusted and linear annualization baselines
- Prediction interval calibration
- Development-stage candidate discovery cutoff performance
- Selected cutoff and supporting rationale
- Independent 2025 annual retrospective simulation
- Model limitations

Development results and independent test results shall be clearly differentiated

Outputs: Interactive HTML report and CSV

### Product 7 — Normalized annual listening review

The principal consumer-facing output

The report shall contain both conventional listening statistics and personalized normalized discovery statistics

For each newly discovered track assigned to the reporting cohort, provide:

| Field | Description |
|---|---|
| Track | Track name |
| Artist | Artist name |
| Album | Album name |
| First exposure date | Earliest positive-duration playback |
| Discovery date | Actual first qualifying trackplay |
| Reporting cohort | Assigned annual discovery cohort |
| Discovery offset | Days relative to January 1 of the reporting year |
| Track age | Available observation period |
| Calendar-year trackplays | Actual qualifying trackplays during the calendar year |
| Calendar-year milliseconds | Actual calendar-year listening duration |
| Observed first-year trackplays | Qualifying trackplays observed within the first 365 days |
| Observed first-year milliseconds | Listening duration observed within the first 365 days |
| Trackplay normalization multiplier | Personalized adjustment factor, where applicable |
| Duration normalization multiplier | Personalized duration adjustment factor, where applicable |
| Projected first-year trackplays | Expected or fully observed first-year trackplays |
| Projected first-year milliseconds | Expected or fully observed first-year listening duration |
| Lower prediction bound | Lower trackplay prediction interval |
| Upper prediction bound | Upper trackplay prediction interval |
| Raw calendar-year rank | Ranking based on calendar-year trackplays within the discovery cohort |
| Raw lifecycle rank | Ranking based on observed first-year trackplays |
| Normalized rank | Ranking based on projected first-year trackplays |
| Normalization rank displacement | Raw lifecycle rank less normalized rank |
| Calendar rank displacement | Raw calendar-year rank less normalized rank |
| Prediction status | Projected or fully observed |

The annual report shall contain separate rankings for:

- Most-played tracks during the calendar year
- Most-played newly discovered tracks
- Normalized newly discovered tracks
- Discoveries most disadvantaged by their discovery date
- Discoveries most positively affected by normalization
- Previously discovered tracks with the greatest sustained listening activity
- Most-played artists
- Most-played albums

All track rankings shall use total listening duration as the secondary sorting criterion

Previously discovered tracks shall not be directly ranked against projected first-year trackplays as though the measures were equivalent

The report shall explicitly distinguish actual measurements from model-derived estimates

Outputs: Interactive HTML report and CSV

## 12. Implementation requirements

### 12.1 Technology

The pipeline should be implemented in Python using an appropriate combination of:

- Polars or pandas for data processing
- DuckDB for analytical queries
- NumPy and SciPy for statistical modeling
- scikit-learn or equivalent libraries for conditional predictive models
- Plotly for interactive visualization
- Parquet for intermediate analytical datasets

All processing shall be executable locally without requiring cloud infrastructure or external API access

### 12.2 Pipeline architecture

The pipeline shall consist of independently executable processing stages:

1. Source ingestion
2. Schema validation
3. Event cleaning and deduplication
4. Track identity reconciliation
5. Metric derivation
6. Discovery and cohort assignment
7. Track lifecycle construction
8. Exploratory data analysis
9. Model fitting
10. Development-stage model validation
11. Discovery cutoff optimization
12. Independent historical validation
13. Production normalization
14. Annual report generation

Intermediate products shall be persisted to avoid unnecessarily repeating expensive operations

The pipeline shall support regeneration of downstream products following changes to upstream configurations or track identity mappings

### 12.3 Configuration

Configuration parameters shall be externalized

Required parameters include:

- Input directory
- Output directory
- Minimum qualifying playback duration
- Reporting timezone
- First-year lifecycle duration
- Washout period
- Training period
- Validation period
- Production reporting year
- Reporting observation cutoff
- Earliest permissible discovery cutoff
- Track identity mapping location
- Candidate model families
- Prediction interval confidence level
- Evaluation metrics
- Cutoff accuracy tolerances
- Random seed, where applicable

The pipeline shall be reusable for subsequent annual retrospectives without requiring manual modifications to the implementation

### 12.4 Reproducibility

Each pipeline execution shall record:

- Source file inventory and checksums
- Configuration parameters
- Track identity mapping version
- Model version
- Dataset partition boundaries
- Execution timestamp
- Relevant dependency versions
- Model evaluation results

Identical inputs, configurations, and software versions shall produce reproducible analytical outputs

### 12.5 Testing

Automated tests shall cover:

- Playback durations of 29,999, 30,000, and 30,001 milliseconds
- Qualifying playback events with skip indicators
- Missing or malformed playback metadata
- Duplicate records across input files
- Legitimate repeated trackplays
- Track identity consolidation
- Discovery date recalculation following track reconciliation
- First exposure versus qualifying discovery
- UTC-to-local timestamp conversion
- Calendar-year boundary attribution
- Leap years and daylight saving transitions
- Discovery cutoff boundaries
- Negative discovery offsets
- Carried-forward December listening
- Exact 365-day lifecycle truncation
- Zero-play days versus unobserved future days
- Missing behavioral indicators
- Trackplay ranking ties resolved by total milliseconds
- Model training and validation isolation
- Prevention of prediction-time information leakage
- Replacement of predictions with fully observed outcomes

## 13. Acceptance criteria

### Data processing

- All compatible Spotify Extended Streaming History JSON files can be ingested automatically
- Trackplay counts are independently reconstructed from playback events
- Playback events are classified according to the configured duration threshold
- Total listening duration is retained independently of trackplay qualification
- Potential recording identity conflicts are identified and reviewable
- Historical discovery dates are preserved across reporting years
- Data quality issues and coverage limitations are explicitly reported

### Statistical modeling

- Normalization parameters are derived exclusively from historical listening behavior
- Trackplay and listening duration normalization are modeled separately
- Training, development, and independent validation datasets remain isolated
- Predictions do not incorporate unavailable future information
- The selected model demonstrates improved ranking performance against baseline methodologies or explicitly reports failure to do so
- Prediction uncertainty is quantified and evaluated
- Discovery cutoff selection is supported by empirical evidence
- No discovery cutoff earlier than December 15 is selected without an explicit configuration change
- Fully observed tracks are not extrapolated beyond their first 365 days

### Reporting

- Actual calendar-year statistics remain unaltered by normalization
- Carried-forward discoveries are not duplicated across discovery cohorts
- Equal trackplay counts are resolved using total listening duration
- Raw and normalized rankings are independently available
- Observed and projected outcomes are clearly differentiated
- Predictions are traceable to the fitted model
- All seven data products are generated reproducibly

## 14. Source data limitations

The Spotify Extended Streaming History documentation does not establish the availability of:

- Explicit playback event identifiers
- Exact playback initiation timestamps
- Complete track duration metadata
- ISRC recording identifiers
- Canonical recording identifiers shared across releases
- Complete playback interruption histories
- Exhaustive definitions of playback initiation and termination reason values

Consequently:

- Playback deduplication requires conservative heuristics
- Estimated playback start timestamps remain approximate
- True track completion percentages cannot be reliably calculated
- Recording identity reconciliation may require manual review
- Playback initiation and termination reasons must be empirically profiled
- First observed discovery may differ from actual discovery outside the available Spotify history

These limitations shall be documented rather than obscured by unsupported assumptions or synthetic data

## 15. Out of scope

- Real-time Spotify integration
- Spotify API enrichment
- Music recommendations
- Cross-user listening comparisons
- External genre classification
- Predicting lifetime track popularity
- Reconstruction of listening activity outside Spotify
- Automatic reconciliation of materially different musical recordings
- Replacing Spotify's native calendar-year listening statistics

The initial implementation is intended to establish a statistically defensible, personalized methodology for comparing newly discovered music independently of its discovery date, while simultaneously producing a more comprehensive retrospective of the listener's actual music consumption

