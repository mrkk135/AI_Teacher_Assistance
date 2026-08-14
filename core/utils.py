# core/utils.py
import fitz  # PyMuPDF
import docx
import pandas as pd
import io

def extract_text(uploaded_file):
    """Extracts text from a Django UploadedFile object in memory."""
    # THE FIX: Changed .filename to .name for Django compatibility
    filename = uploaded_file.name.lower()
    text = ""
    
    try:
        if filename.endswith('.pdf'):
            doc = fitz.open("pdf", uploaded_file.read())
            for page in doc:
                text += page.get_text()
        elif filename.endswith('.docx'):
            # docx requires a BytesIO stream
            doc = docx.Document(io.BytesIO(uploaded_file.read()))
            for para in doc.paragraphs:
                text += para.text + "\n"
        elif filename.endswith('.csv'):
            df = pd.read_csv(uploaded_file)
            text = df.to_string()
        elif filename.endswith('.txt'):
            text = uploaded_file.read().decode('utf-8')
        else:
            return "Unsupported file format."
    except Exception as e:
        return f"Error reading file: {e}"
        
    return text