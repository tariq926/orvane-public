//! Silero VAD via ONNX Runtime (`ort`), matching `orvane_audio.vad`.

use crate::protocol::{FRAME_BYTES, FRAME_SAMPLES, SAMPLE_RATE};
use ndarray::{Array1, Array2, Array3};
use ort::session::builder::GraphOptimizationLevel;
use ort::session::Session;
use ort::value::Tensor;
use std::path::Path;
use thiserror::Error;

#[derive(Debug, Error)]
pub enum VadError {
    #[error("onnx: {0}")]
    Onnx(String),
    #[error("frame must be exactly {FRAME_BYTES} bytes")]
    FrameSize,
    #[error("model returned an invalid probability")]
    BadProbability,
}

pub struct SileroVad {
    session: Session,
    state: Array3<f32>,
    context: Array2<f32>,
}

impl SileroVad {
    pub fn load(model: &Path) -> Result<Self, VadError> {
        let session = Session::builder()
            .map_err(|e| VadError::Onnx(e.to_string()))?
            .with_optimization_level(GraphOptimizationLevel::Level3)
            .map_err(|e| VadError::Onnx(e.to_string()))?
            .with_intra_threads(1)
            .map_err(|e| VadError::Onnx(e.to_string()))?
            .commit_from_file(model)
            .map_err(|e| VadError::Onnx(e.to_string()))?;
        Ok(Self {
            session,
            state: Array3::<f32>::zeros((2, 1, 128)),
            context: Array2::<f32>::zeros((1, 64)),
        })
    }

    pub fn reset(&mut self) {
        self.state.fill(0.0);
        self.context.fill(0.0);
    }

    pub fn probability(&mut self, frame: &[u8]) -> Result<f32, VadError> {
        if frame.len() != FRAME_BYTES {
            return Err(VadError::FrameSize);
        }
        let mut samples = Vec::with_capacity(FRAME_SAMPLES);
        for chunk in frame.chunks_exact(2) {
            let s = i16::from_le_bytes([chunk[0], chunk[1]]) as f32 / 32768.0;
            samples.push(s);
        }
        // Silero v5/v6 expects context || frame as input and returns (prob, state, context).
        let mut input = self.context.as_slice().unwrap().to_vec();
        input.extend_from_slice(&samples);
        let input_arr = Array2::from_shape_vec((1, input.len()), input)
            .map_err(|e| VadError::Onnx(e.to_string()))?;
        let sr = Array1::from_vec(vec![SAMPLE_RATE as i64]);

        let input_tensor = Tensor::from_array(input_arr).map_err(|e| VadError::Onnx(e.to_string()))?;
        let state_tensor =
            Tensor::from_array(self.state.clone()).map_err(|e| VadError::Onnx(e.to_string()))?;
        let sr_tensor = Tensor::from_array(sr).map_err(|e| VadError::Onnx(e.to_string()))?;

        let outputs = self
            .session
            .run(ort::inputs![
                "input" => input_tensor,
                "state" => state_tensor,
                "sr" => sr_tensor,
            ])
            .map_err(|e| VadError::Onnx(e.to_string()))?;

        let prob = outputs[0]
            .try_extract_tensor::<f32>()
            .map_err(|e| VadError::Onnx(e.to_string()))?;
        let p = *prob.1.first().ok_or(VadError::BadProbability)?;
        if !(0.0..=1.0).contains(&p) {
            return Err(VadError::BadProbability);
        }

        if let Ok((_shape, data)) = outputs[1].try_extract_tensor::<f32>() {
            if data.len() == self.state.len() {
                self.state
                    .as_slice_mut()
                    .unwrap()
                    .copy_from_slice(data);
            }
        }
        if outputs.len() > 2 {
            if let Ok((_shape, data)) = outputs[2].try_extract_tensor::<f32>() {
                if data.len() == self.context.len() {
                    self.context
                        .as_slice_mut()
                        .unwrap()
                        .copy_from_slice(data);
                }
            }
        }
        Ok(p)
    }
}
