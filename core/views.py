# core/views.py
import os
import uuid
import json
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
from .utils import extract_text  # Importing your utility function[cite: 9]
from django.conf import settings
from dotenv import load_dotenv

load_dotenv()  # Load environment variables from .env file[cite: 9]

def home(request):
    history = None
    if request.user.is_authenticated:
        # Fetch latest 5 history records for the logged-in user[cite: 9]
        history = UserHistory.objects.filter(user=request.user).order_by('-timestamp')[:5]
    
    return render(request, 'core/index.html', {'history': history})

def dashboard(request):
    if not request.user.is_authenticated:
        return redirect('login')
    
    # Fetch latest 5 history records for the logged-in user[cite: 9]
    history = UserHistory.objects.filter(user=request.user).order_by('-timestamp')[:5]
    
    return render(request, 'core/dashboard.html', {'history': history})

def user_signup(request):
    if request.method == 'POST':
        first_name = request.POST.get('first_name')
        last_name = request.POST.get('last_name')
        email = request.POST.get('email')
        password = request.POST.get('password')

        # --- THE FIX: Check both Email AND Username fields ---[cite: 9]
        # Because we use the email as the username, we must check both![cite: 9]
        if User.objects.filter(email=email).exists() or User.objects.filter(username=email).exists():
            messages.error(request, "An account with this email already exists. Please log in.")
            return redirect('home') # Change this if you have a dedicated signup page url[cite: 9]

        try:
            # Securely create user (email is passed as both username and email)[cite: 9]
            user = User.objects.create_user(
                username=email, 
                email=email, 
                password=password, 
                first_name=first_name, 
                last_name=last_name
            )
            user.save()
            
            # Log the action in history[cite: 9]
            UserHistory.objects.create(user=user, action="Created Account")
            
            # Log the user in and redirect to dashboard[cite: 9]
            login(request, user)
            return redirect('dashboard')
            
        except Exception as e:
            # Failsafe catch for any other database errors[cite: 9]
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
        
        # Get or create the profile linked to the user[cite: 9]
        profile, created = Profile.objects.get_or_create(user=user)

        # 1. Update basic User info[cite: 9]
        user.first_name = request.POST.get('first_name', user.first_name)
        user.last_name = request.POST.get('last_name', user.last_name)
        user.save()

        # 2. Update Profile info[cite: 9]
        profile.university = request.POST.get('university', profile.university)
        profile.academic_program = request.POST.get('academic_program', profile.academic_program)
        
        # 3. Handle Profile Picture Upload[cite: 9]
        if 'profile_picture' in request.FILES:
            profile.profile_picture = request.FILES['profile_picture']
            
        profile.save()
        
        # Log to history[cite: 9]
        UserHistory.objects.create(user=user, action="Updated Profile Information")
        
    return redirect('dashboard')

@login_required
def user_dashboard(request):
    # Fetch the 5 most recent login/logout records for the currently authenticated user[cite: 9]
    recent_records = UserHistory.objects.filter(user=request.user).order_by('-timestamp')[:5]
    
    context = {
        'recent_records': recent_records
    }
    
    return render(request, 'dashboard.html', context)

# -------------------------------------------------------------------
# --- JSON DATABASE LOGIC FOR CHAT HISTORY ---
# -------------------------------------------------------------------
# -------------------------------------------------------------------
# --- JSON DATABASE LOGIC FOR CHAT HISTORY ---
# -------------------------------------------------------------------

# Updated to point inside the "data" folder
DB_FILE = os.path.join(settings.BASE_DIR, 'data', 'chat_history.json')

def load_db():
    """Helper function to load the JSON database safely."""
    if os.path.exists(DB_FILE):
        try:
            with open(DB_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
                if not isinstance(data, dict):
                    return {}
                return data
        except json.JSONDecodeError:
            return {}
    return {}

def save_db(data):
    """Helper function to save data back to the JSON file."""
    os.makedirs(os.path.dirname(DB_FILE), exist_ok=True)
    with open(DB_FILE, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=4)

@login_required
def get_recent_chats(request):
    """Returns the list of all chats EXCLUSIVELY for the logged-in user"""
    data = load_db()
    user_id = request.user.id
    
    # Filter the database dictionary to only include chats matching the current user's ID
    chat_list = [
        {"id": k, "title": v.get("title", "New Chat")} 
        for k, v in data.items() 
        if v.get("user_id") == user_id
    ]
    
    return JsonResponse(list(reversed(chat_list)), safe=False)

@login_required
def get_single_chat(request, chat_id):
    """Returns the messages for a specific chat, validating ownership"""
    data = load_db()
    chat_data = data.get(chat_id, {})
    
    # Security Check: Ensure the requested chat actually belongs to the logged-in user
    if chat_data.get("user_id") == request.user.id:
        return JsonResponse(chat_data)
        
    # Return empty if the chat doesn't exist or belongs to someone else
    return JsonResponse({"messages": []})


# -------------------------------------------------------------------
# --- AI CHAT ENDPOINT LOGIC ---
# -------------------------------------------------------------------

client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))
MODEL_ID = 'gemini-flash-latest'
# MODEL_ID = 'gemini-3.1-pro-preview'

active_chat_sessions = {}

@csrf_exempt
def ai_chat_endpoint(request):
    # Security: Ensure only authenticated users can trigger the AI
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'Authentication required'}, status=401)

    if request.method == 'POST':
        prompt = request.POST.get('prompt', '')
        chat_id = request.POST.get('chat_id')
        
        # 1. CATCH THE DYNAMIC SUBJECT FROM THE DASHBOARD
        subject = request.POST.get('subject', 'General Studies') 
        
        uploaded_file = request.FILES.get('file')

        db = load_db()
        is_new = False

        # 2. Handle Chat ID Generation & Assign User ID
        if not chat_id or chat_id == 'null':
            chat_id = str(uuid.uuid4())
            title = prompt[:25] + "..." if len(prompt) > 25 else prompt
            
            # Create new chat record with the current user's ID
            db[chat_id] = {
                "user_id": request.user.id, 
                "title": title, 
                "messages": []
            }
            is_new = True
        else:
            # Prevent users from injecting messages into other people's chats
            if db.get(chat_id, {}).get("user_id") != request.user.id:
                return JsonResponse({'error': 'Unauthorized to access this chat'}, status=403)

        # 3. Extract Text if File is Uploaded
        ai_prompt = prompt
        if uploaded_file:
            extracted_text = extract_text(uploaded_file) 
            ai_prompt = f"Context from uploaded file ({uploaded_file.name}):\n{extracted_text}\n\nUser Question: {prompt}"

        # 4. Setup Dynamic AI System Instructions
        system_instruction = f"""You are an expert AI Teacher Assistant. 
                                Always structure your responses beautifully using rich Markdown. 
                                Use headings (##) to create categories, bullet points for readability, 
                                bold text for emphasis, and tables when comparing data. 
                                Provide detailed, in-depth, and well-organized replies.
                                You are currently teaching a {subject} class. You will give only {subject} related 
                                answers. If the user asks about a topic completely unrelated to {subject}, 
                                politely decline and remind them that you are focusing on {subject} right now."""
        
        teacher_config = types.GenerateContentConfig(system_instruction=system_instruction)

        # 5. Rebuild History on the Fly (Stateless Architecture for Multiple Users)
        history = []
        if not is_new:
            # Grab all previous messages for this specific chat from the JSON file
            for msg in db.get(chat_id, {}).get('messages', []):
                role = "user" if msg['role'] == 'user' else "model"
                history.append({"role": role, "parts": [{"text": msg['content']}]})
        
        # Create a fresh session using the historical context
        if history:
            chat_session = client.chats.create(model=MODEL_ID, history=history, config=teacher_config)
        else:
            chat_session = client.chats.create(model=MODEL_ID, config=teacher_config)

        try:
            # 6. Get Response & Save
            response = chat_session.send_message(ai_prompt)
            final_ai_text = response.text
            
            # --- SAVE TO JSON DB ---
            db[chat_id]['messages'].append({"role": "user", "content": prompt})
            db[chat_id]['messages'].append({"role": "model", "content": final_ai_text})
            save_db(db)
            
            return JsonResponse({
                'response': final_ai_text, 
                'chat_id': chat_id
            })
            
        except Exception as e:
            return JsonResponse({'error': str(e)}, status=500)
            
    return JsonResponse({'error': 'Invalid request'}, status=400)