# core/views.py
import os
import uuid
import json
import time
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from .models import UserHistory, Profile, Chat
from django.shortcuts import render, redirect
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.models import User
from django.contrib import messages
from django.views.decorators.csrf import csrf_exempt
from google import genai
from google.genai import types
from google.genai import errors
from .utils import extract_text  
from django.conf import settings
from dotenv import load_dotenv
from openai import OpenAI

load_dotenv() 

# -------------------------------------------------------------------
# --- INITIALIZE CLOUDFLARE (PRIMARY) & GEMINI (SECONDARY) ---
# -------------------------------------------------------------------

# 1. Cloudflare AI Setup (Primary)
ACCOUNT_ID = os.getenv("CLOUDFLARE_ACCOUNT_ID")
API_TOKEN = os.getenv("CLOUDFLARE_API_TOKEN")

cf_client = None
if ACCOUNT_ID and API_TOKEN:
    cf_client = OpenAI(
        api_key=API_TOKEN,
        base_url=f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT_ID}/ai/v1",
    )

# 2. Gemini AI Setup (Secondary)
gemini_client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))

def get_best_available_model():
    """Finds an active, valid model supported by the current API key."""
    try:
        available_models = [m.name.replace("models/", "") for m in gemini_client.models.list()]
        for m in available_models:
            if "flash" in m.lower() and "image" not in m.lower() and "embed" not in m.lower() and "2.5" not in m:
                return m
        for m in available_models:
            if "gemini" in m.lower() and "embed" not in m.lower() and "2.5" not in m:
                return m
    except Exception:
        pass
    return "gemini-2.5-flash"

GEMINI_MODEL_ID = get_best_available_model()



# -------------------------------------------------------------------
# --- For Load  favicon.ico in all pages ---
# -------------------------------------------------------------------

# def icon(request):
#     return render(request, 'core/favicon.ico', content_type='image/x-icon')



# -------------------------------------------------------------------
# --- STANDARD DJANGO VIEWS ---
# -------------------------------------------------------------------

def home(request):
    history = None
    if request.user.is_authenticated:
        history = UserHistory.objects.filter(user=request.user).order_by('-timestamp')[:5]
    return render(request, 'core/index.html', {'history': history})

def dashboard(request):
    if not request.user.is_authenticated:
        return redirect('login')
    history = UserHistory.objects.filter(user=request.user).order_by('-timestamp')[:5]
    return render(request, 'core/dashboard.html', {'history': history})

def user_signup(request):
    if request.method == 'POST':
        first_name = request.POST.get('first_name')
        last_name = request.POST.get('last_name')
        email = request.POST.get('email')
        password = request.POST.get('password')

        if User.objects.filter(email=email).exists() or User.objects.filter(username=email).exists():
            messages.error(request, "An account with this email already exists. Please log in.")
            return redirect('home') 

        try:
            user = User.objects.create_user(
                username=email, email=email, password=password, 
                first_name=first_name, last_name=last_name
            )
            user.save()
            UserHistory.objects.create(user=user, action="Created Account")
            login(request, user)
            return redirect('dashboard')
        except Exception as e:
            messages.error(request, f"An error occurred: {str(e)}")
            return redirect('home')
    return redirect('home')

def user_login(request):
    if request.method == 'POST':
        email = request.POST.get('email')
        password = request.POST.get('password')
        
        user = authenticate(request, username=email, password=password)
        if user is not None:
            login(request, user)
            UserHistory.objects.create(user=user, action="Logged in")
            return redirect('home')
        else:
            messages.error(request, "Invalid email or password.")
            return redirect('home')
    return redirect('home')

def user_logout(request):
    if request.user.is_authenticated:
        UserHistory.objects.create(user=request.user, action="Logged out")
        logout(request)
    return redirect('home')

@login_required(login_url='home')
def update_profile(request):
    if request.method == 'POST':
        user = request.user
        profile, created = Profile.objects.get_or_create(user=user)

        user.first_name = request.POST.get('first_name', user.first_name)
        user.last_name = request.POST.get('last_name', user.last_name)
        user.save()

        profile.university = request.POST.get('university', profile.university)
        profile.academic_program = request.POST.get('academic_program', profile.academic_program)
        
        if 'profile_picture' in request.FILES:
            profile.profile_picture = request.FILES['profile_picture']
            
        profile.save()
        UserHistory.objects.create(user=user, action="Updated Profile Information")
        
    return redirect('dashboard')

@login_required
def user_dashboard(request):
    recent_records = UserHistory.objects.filter(user=request.user).order_by('-timestamp')[:5]
    return render(request, 'dashboard.html', {'recent_records': recent_records})

# -------------------------------------------------------------------
# --- JSON DATABASE LOGIC FOR CHAT HISTORY ---
# -------------------------------------------------------------------

DB_FILE = os.path.join(settings.BASE_DIR, 'data', 'chat_history.json')

def load_db():
    if os.path.exists(DB_FILE):
        try:
            with open(DB_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
                return data if isinstance(data, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}

def save_db(data):
    os.makedirs(os.path.dirname(DB_FILE), exist_ok=True)
    with open(DB_FILE, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=4)

@login_required
def get_recent_chats(request):
    data = load_db()
    user_id = request.user.id
    chat_list = [
        {"id": k, "title": v.get("title", "New Chat")} 
        for k, v in data.items() if v.get("user_id") == user_id
    ]
    return JsonResponse(list(reversed(chat_list)), safe=False)

@login_required
def get_single_chat(request, chat_id):
    data = load_db()
    chat_data = data.get(chat_id, {})
    if chat_data.get("user_id") == request.user.id:
        return JsonResponse(chat_data)
    return JsonResponse({"messages": []})

# -------------------------------------------------------------------
# --- AI CHAT ENDPOINT (PRIMARY: CLOUDFLARE, SECONDARY: GEMINI) ---
# -------------------------------------------------------------------

@csrf_exempt
def ai_chat_endpoint(request):
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'Authentication required'}, status=401)

    if request.method == 'POST':
        prompt = request.POST.get('prompt', '').strip()
        chat_id = request.POST.get('chat_id')
        subject = request.POST.get('subject', 'Computer Science')
        uploaded_file = request.FILES.get('file')

        if not prompt and not uploaded_file:
            return JsonResponse({'error': 'Please provide a question or upload a file.'}, status=400)

        db = load_db()
        is_new = False

        if not chat_id or chat_id == 'null':
            chat_id = str(uuid.uuid4())
            title = prompt[:25] + "..." if len(prompt) > 25 else (prompt or "Uploaded Document")
            db[chat_id] = {"user_id": request.user.id, "title": title, "messages": []}
            is_new = True
        else:
            chat_data = db.get(chat_id)
            if not chat_data:
                return JsonResponse({'error': 'Chat session not found'}, status=404)
            if chat_data.get("user_id") != request.user.id:
                return JsonResponse({'error': 'Unauthorized'}, status=403)

        ai_prompt = prompt
        if uploaded_file:
            try:
                extracted_text = extract_text(uploaded_file)
                ai_prompt = f"Context from uploaded file ({uploaded_file.name}):\n{extracted_text}\n\nUser Question: {prompt}"
            except Exception as e:
                return JsonResponse({'error': f"Failed to extract file text: {str(e)}"}, status=500)

        system_instruction = f"""You are an expert AI Teacher Assistant. 
Always structure your responses beautifully using rich Markdown. Use headings, 
bullet points, bold text for emphasis, and tables. 
You are currently teaching a {subject} class. Give only {subject} related answers. 
if anyone you answer but at the end of your answer you must say "I hope this helps! 
If you have any more questions, feel free to ask. 
just change the subject name to the subject name provided by the user in the dashboard."""
        
        # Build Payload for Primary (Cloudflare / OpenAI format)
        cf_messages = [{"role": "system", "content": system_instruction}]
        
        # Build Payload for Secondary (Gemini format)
        gemini_contents = []

        if not is_new:
            for msg in db.get(chat_id, {}).get('messages', []):
                # Cloudflare mapping
                cf_role = "assistant" if msg['role'] == 'model' else "user"
                cf_messages.append({"role": cf_role, "content": msg['content']})
                
                # Gemini mapping
                gem_role = "model" if msg['role'] == 'model' else "user"
                gemini_contents.append(
                    types.Content(role=gem_role, parts=[types.Part.from_text(text=msg['content'])])
                )

        cf_messages.append({"role": "user", "content": ai_prompt})
        gemini_contents.append(types.Content(role="user", parts=[types.Part.from_text(text=ai_prompt)]))

        final_ai_text = None

        # --- ATTEMPT 1: CLOUDFLARE AI (PRIMARY) ---
        try:
            if not cf_client:
                raise ValueError("Cloudflare credentials missing")
                
            response = cf_client.chat.completions.create(
                model="@cf/meta/llama-3.2-3b-instruct",
                messages=cf_messages,
            )
            final_ai_text = response.choices[0].message.content or ""
            
        except Exception as cf_e:
            print(f"⚠️ Primary model (Cloudflare) failed: {cf_e}. Switching to Gemini...")
            
            # --- ATTEMPT 2: GEMINI (SECONDARY) ---
            try:
                teacher_config = types.GenerateContentConfig(
                    system_instruction=system_instruction,
                    temperature=0.7
                )
                backup_response = gemini_client.models.generate_content(
                    model=GEMINI_MODEL_ID,
                    contents=gemini_contents,
                    config=teacher_config
                )
                final_ai_text = backup_response.text
            except Exception as gem_e:
                print(f"🚨 Secondary model (Gemini) failed: {str(gem_e)}")
                final_ai_text = "Sorry, all AI models are currently overwhelmed or unavailable. Please try again later."

        # Save to DB
        try:
            db = load_db()
            if chat_id not in db:
                db[chat_id] = {"user_id": request.user.id, "title": f"{prompt}", "messages": []}
                
            db[chat_id]['messages'].append({"role": "user", "content": prompt or "Uploaded file analysis"})
            db[chat_id]['messages'].append({"role": "model", "content": final_ai_text})
            save_db(db)
            
            return JsonResponse({'response': final_ai_text, 'chat_id': chat_id})
            
        except Exception as db_error:
            print(f"❌ Database error: {db_error}")
            return JsonResponse({'error': 'Failed to save conversation history.'}, status=500)

    return JsonResponse({'error': 'Invalid request method'}, status=400)
