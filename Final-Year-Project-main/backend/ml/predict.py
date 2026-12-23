import joblib
import pandas as pd
import numpy as np
import os
import io
import logging

from aws_utils import download_model_from_s3

logger = logging.getLogger(__name__)

# Set directories
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MODELS_DIR = os.path.join(BASE_DIR, 'models')

# Try to load model from S3 first, then local
model = None
model_columns = None

# Attempt S3 download if configured
if os.environ.get("USE_AWS_S3", "false").lower() == "true":
    s3_model = download_model_from_s3("models/price_model.pkl")
    s3_columns = download_model_from_s3("models/columns.pkl")
    if s3_model is not None:
        model = s3_model
        logger.info("Model loaded from AWS S3")
    if s3_columns is not None:
        model_columns = s3_columns
        logger.info("Model columns loaded from AWS S3")

# Fall back to local files if S3 failed or not configured
if model is None:
    try:
        model = joblib.load(os.path.join(MODELS_DIR, 'price_model.pkl'))
    except FileNotFoundError:
        model = None
        print("Warning: Model file not found locally or in S3.")

if model_columns is None:
    try:
        model_columns = joblib.load(os.path.join(MODELS_DIR, 'columns.pkl'))
    except FileNotFoundError:
        model_columns = None
        print("Warning: Model columns file not found locally or in S3.")

def predict_price(input_dict):
    """
    Predicts crop price based on input data.
    input_dict = {
        'Commodity': 'Potato',
        'State': 'Gujarat',
        'Min Price': 1000,
        'Max Price': 1500
    }
    """
    if model is None or model_columns is None:
        return "Model not found."

    # 1. Convert input dictionary to DataFrame
    input_df = pd.DataFrame([input_dict])

    # 2. One-hot encode categorical features
    input_df = pd.get_dummies(input_df, columns=['Commodity', 'State'])

    # 3. Align the categorical columns with the trained model columns
    # Reindex fills missing columns with 0 and ensures the order is identical
    input_df = input_df.reindex(columns=model_columns, fill_value=0)

    # 4. Predict
    prediction = model.predict(input_df)

    return np.round(prediction[0], 2)

if __name__ == "__main__":
    # Test sample input
    sample_input = {
        'Commodity': 'Potato',
        'State': 'Gujarat',
        'Min Price': 1000,
        'Max Price': 1500
    }

    if model:
        print(f"Sample Input: {sample_input}")
        prediction = predict_price(sample_input)
        print(f"Predicted Modal Price: {prediction}")
    else:
        print("\nEnsure you've trained the model by running 'python train.py' in this directory.")
