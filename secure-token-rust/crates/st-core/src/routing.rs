use chrono::{DateTime, TimeDelta, Utc};

#[derive(Clone, Copy)]
pub struct SwitchCosts {
    pub stay: i64,
    pub switch: i64,
    pub reload: i64,
    pub candidate_quality: f64,
}

#[derive(Clone, Copy)]
pub struct Hysteresis {
    pub minimum_savings: i64,
    pub minimum_quality: f64,
    pub minimum_dwell: TimeDelta,
}

impl Hysteresis {
    pub fn permits(
        self,
        costs: SwitchCosts,
        last_switch: DateTime<Utc>,
        now: DateTime<Utc>,
    ) -> bool {
        let savings = i128::from(costs.stay) - i128::from(costs.switch) - i128::from(costs.reload);
        now.signed_duration_since(last_switch) >= self.minimum_dwell
            && savings > i128::from(self.minimum_savings)
            && costs.candidate_quality >= self.minimum_quality
    }
}

pub fn solvent(reserve: i64, projected_payout: i64) -> bool {
    reserve >= 0
        && projected_payout >= 0
        && i128::from(reserve) * 2 >= i128::from(projected_payout) * 3
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn hysteresis_requires_strict_savings_dwell_and_quality() {
        let now = Utc::now();
        let config = Hysteresis {
            minimum_savings: 5,
            minimum_quality: 0.75,
            minimum_dwell: TimeDelta::seconds(10),
        };
        let mut costs = SwitchCosts {
            stay: 20,
            switch: 10,
            reload: 5,
            candidate_quality: 0.8,
        };
        assert!(!config.permits(costs, now - TimeDelta::seconds(10), now));
        costs.reload = 4;
        assert!(!config.permits(costs, now - TimeDelta::seconds(9), now));
        assert!(config.permits(costs, now - TimeDelta::seconds(10), now));
        costs.candidate_quality = 0.74;
        assert!(!config.permits(costs, now - TimeDelta::seconds(10), now));
        assert!(solvent(150, 100));
        assert!(!solvent(149, 100));
    }
}
