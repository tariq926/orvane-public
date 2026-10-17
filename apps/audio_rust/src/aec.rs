//! In-process NLMS echo cancellation (Python `software_aec` port).

const DEFAULT_TAPS: usize = 512;
const DEFAULT_MU: f64 = 0.05;
const FULL_SCALE: f64 = 32768.0;

pub struct SoftwareEchoCanceller {
    taps: usize,
    mu: f64,
    weights: Vec<f64>,
    reference: Vec<f64>,
}

impl SoftwareEchoCanceller {
    pub fn new() -> Self {
        Self {
            taps: DEFAULT_TAPS,
            mu: DEFAULT_MU,
            weights: vec![0.0; DEFAULT_TAPS],
            reference: vec![0.0; DEFAULT_TAPS],
        }
    }

    pub fn push_reference(&mut self, pcm: &[u8]) {
        if pcm.is_empty() || !pcm.len().is_multiple_of(2) {
            return;
        }
        let samples: Vec<f64> = pcm
            .as_chunks::<2>()
            .0
            .iter()
            .map(|pair| f64::from(i16::from_le_bytes(*pair)) / FULL_SCALE)
            .collect();
        if samples.len() >= self.taps {
            self.reference = samples[samples.len() - self.taps..].to_vec();
            return;
        }
        let keep = self.taps - samples.len();
        let mut next = self.reference[self.reference.len() - keep..].to_vec();
        next.extend_from_slice(&samples);
        self.reference = next;
    }

    pub fn process(&mut self, pcm: &[u8]) -> Vec<u8> {
        if pcm.is_empty() || !pcm.len().is_multiple_of(2) {
            return pcm.to_vec();
        }
        let mut out = Vec::with_capacity(pcm.len());
        for pair in pcm.as_chunks::<2>().0 {
            let sample = f64::from(i16::from_le_bytes(*pair)) / FULL_SCALE;
            let estimate: f64 = self
                .weights
                .iter()
                .zip(self.reference.iter())
                .map(|(w, r)| w * r)
                .sum();
            let error = sample - estimate;
            let norm: f64 = self.reference.iter().map(|r| r * r).sum::<f64>() + 1e-8;
            for i in 0..self.taps {
                self.weights[i] += (self.mu * error / norm) * self.reference[i];
            }
            self.reference.rotate_left(1);
            self.reference[self.taps - 1] = 0.0;
            let clipped = (error * FULL_SCALE).clamp(-32768.0, 32767.0) as i16;
            out.extend_from_slice(&clipped.to_le_bytes());
        }
        out
    }
}

impl Default for SoftwareEchoCanceller {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn process_preserves_length() {
        let mut aec = SoftwareEchoCanceller::new();
        let pcm = [0u8, 4, 0, 8, 0, 12, 0, 16];
        aec.push_reference(&pcm);
        assert_eq!(aec.process(&pcm).len(), pcm.len());
    }
}
