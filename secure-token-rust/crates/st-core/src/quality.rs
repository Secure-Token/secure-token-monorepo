use serde::{Deserialize, Serialize};

use crate::Error;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Band {
    Pass,
    Partial,
    Fail,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Fault {
    Model,
    Prompt,
    Platform,
    DeveloperEnvironment,
    Unknown,
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize)]
pub struct Signals {
    pub tests: f64,
    pub semantic: f64,
    pub static_analysis: f64,
    pub delta: f64,
    pub confidence: f64,
    pub build_failed: bool,
    pub critical_finding: bool,
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize)]
pub struct Quality {
    pub score: f64,
    pub confidence: f64,
    pub band: Band,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Decision {
    Review,
    Reject,
    Credit { tokens: i64, free_rerun: bool },
}

pub fn score(s: Signals) -> Result<Quality, Error> {
    if [
        s.tests,
        s.semantic,
        s.static_analysis,
        s.delta,
        s.confidence,
    ]
    .into_iter()
    .any(|value| !(0.0..=1.0).contains(&value))
    {
        return Err(Error::Invalid("signals must be finite and in [0, 1]"));
    }
    let mut quality =
        0.40 * s.tests + 0.30 * s.semantic + 0.15 * s.static_analysis + 0.15 * s.delta;
    if s.build_failed || s.critical_finding {
        quality = quality.min(0.20);
    }
    Ok(Quality {
        score: quality,
        confidence: s.confidence,
        band: band(quality),
    })
}

pub fn band(quality: f64) -> Band {
    if quality >= 0.75 {
        Band::Pass
    } else if quality >= 0.45 {
        Band::Partial
    } else {
        Band::Fail
    }
}

pub fn decision(q: Quality, fault: Fault, eligible: i64, cap: i64) -> Decision {
    if q.confidence < 0.60
        || fault == Fault::Unknown
        || (fault == Fault::Platform && q.band == Band::Pass)
    {
        return Decision::Review;
    }
    let credit = match (fault, q.band) {
        (Fault::Platform, _) | (Fault::Model, Band::Fail) => eligible,
        (Fault::Model, Band::Partial) => {
            // Basis points bound the float conversion and i128 avoids multiplication overflow.
            let basis_points = ((1.0 - q.score) * 10_000.0).round().clamp(0.0, 10_000.0) as i128;
            (i128::from(eligible) * basis_points / 10_000) as i64
        }
        _ => return Decision::Reject,
    }
    .min(cap);
    if credit <= 0 {
        Decision::Reject
    } else {
        Decision::Credit {
            tokens: credit,
            free_rerun: fault == Fault::Platform,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn signals(value: f64) -> Signals {
        Signals {
            tests: value,
            semantic: value,
            static_analysis: value,
            delta: value,
            confidence: 0.90,
            build_failed: false,
            critical_finding: false,
        }
    }

    #[test]
    fn weighted_bands_cap_and_review() {
        let mut checks = signals(1.0);
        checks.critical_finding = true;
        let fail = score(checks).expect("valid inputs");
        assert_eq!(fail.score, 0.2);
        assert_eq!(
            decision(fail, Fault::Model, 100, 90),
            Decision::Credit {
                tokens: 90,
                free_rerun: false
            }
        );
        assert_eq!(decision(fail, Fault::Prompt, 100, 90), Decision::Reject);
        assert_eq!(
            score(signals(0.75)).expect("passing boundary").band,
            Band::Pass
        );
        let partial = score(signals(0.50)).expect("partial");
        assert_eq!(partial.band, Band::Partial);
        assert_eq!(
            decision(partial, Fault::Model, 100, 90),
            Decision::Credit {
                tokens: 50,
                free_rerun: false
            }
        );
        checks.confidence = 0.59;
        assert_eq!(
            decision(
                score(checks).expect("low confidence"),
                Fault::Model,
                100,
                100
            ),
            Decision::Review
        );
        assert!(score(signals(f64::NAN)).is_err());
    }
}
