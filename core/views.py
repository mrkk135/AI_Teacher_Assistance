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

load_dotenv() 

def home(request):
    history = None
    if request.user.is_authenticated:
        # Fetch latest 5 history records for the logged-in user
        history = UserHistory.objects.filter(user=request.user).order_by('-timestamp')[:5]
    
    return render(request, 'core/index.html', {'history': history})

def dashboard(request):
    if not request.user.is_authenticated:
        return redirect('login')
    
    # Fetch latest 5 history records for the logged-in user
    history = UserHistory.objects.filter(user=request.user).order_by('-timestamp')[:5]
    
    return render(request, 'core/dashboard.html', {'history': history})

def user_signup(request):
    if request.method == 'POST':
        first_name = request.POST.get('first_name')
        last_name = request.POST.get('last_name')
        email = request.POST.get('email')
        password = request.POST.get('password')

        # --- THE FIX: Check both Email AND Username fields ---
        # Because we use the email as the username, we must check both!
        if User.objects.filter(email=email).exists() or User.objects.filter(username=email).exists():
            messages.error(request, "An account with this email already exists. Please log in.")
            return redirect('home') 

        try:
            # Securely create user (email is passed as both username and email)
            user = User.objects.create_user(
                username=email, 
                email=email, 
                password=password, 
                first_name=first_name, 
                last_name=last_name
            )
            user.save()
            
            # Log the action in history
            UserHistory.objects.create(user=user, action="Created Account")
            
            # Log the user in and redirect to dashboard
            login(request, user)
            return redirect('dashboard')
            
        except Exception as e:
            # Failsafe catch for any other database errors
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
        
        # Get or create the profile linked to the user
        profile, created = Profile.objects.get_or_create(user=user)

        # 1. Update basic User info
        user.first_name = request.POST.get('first_name', user.first_name)
        user.last_name = request.POST.get('last_name', user.last_name)
        user.save()

        # 2. Update Profile info
        profile.university = request.POST.get('university', profile.university)
        profile.academic_program = request.POST.get('academic_program', profile.academic_program)
        
        # 3. Handle Profile Picture Upload
        if 'profile_picture' in request.FILES:
            profile.profile_picture = request.FILES['profile_picture']
            
        profile.save()
        
        # Log to history
        UserHistory.objects.create(user=user, action="Updated Profile Information")
        
    return redirect('dashboard')

@login_required
def user_dashboard(request):
    # Fetch the 5 most recent login/logout records for the currently authenticated user
    recent_records = UserHistory.objects.filter(user=request.user).order_by('-timestamp')[:5]
    
    context = {
        'recent_records': recent_records
    }
    
    return render(request, 'dashboard.html', context)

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
# --- INITIALIZE GEMINI CLIENT & MODEL DISCOVERY ---
# -------------------------------------------------------------------

client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))

def get_best_available_model():
    """
    Dynamically finds an active, valid model supported by the current API key.
    Prioritizes lightweight 'flash' models to avoid strict quota rate limits.
    """
    try:
        available_models = []
        for model in client.models.list():
            # Filter model name to clean format
            model_id = model.name.replace("models/", "")
            available_models.append(model_id)

        # 1. Look for a Flash model first (excluding deprecated 2.5 models)
        for m in available_models:
            if "flash" in m.lower() and "image" not in m.lower() and "embed" not in m.lower() and "2.5" not in m:
                print(f"✅ Auto-selected Gemini Flash Model: {m}")
                return m

        # 2. Look for any active generation model (excluding deprecated 2.5 models)
        for m in available_models:
            if "gemini" in m.lower() and "embed" not in m.lower() and "2.5" not in m:
                print(f"✅ Auto-selected Gemini Model: {m}")
                return m

    except Exception as e:
        print(f"⚠️ Could not dynamically list models ({e}). Falling back to default.")

    # Fallback to latest generation if list fails
    return "gemini-3.6-flash"

# Cache the active model ID on server startup
MODEL_ID = get_best_available_model()


# -------------------------------------------------------------------
# --- AI CHAT ENDPOINT ---
# -------------------------------------------------------------------

@csrf_exempt
def ai_chat_endpoint(request):
    # Security: Ensure only authenticated users can trigger the AI
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'Authentication required'}, status=401)

    if request.method == 'POST':
        prompt = request.POST.get('prompt', '').strip()
        chat_id = request.POST.get('chat_id')
        subject = request.POST.get('subject', 'Computer Science')
        uploaded_file = request.FILES.get('file')

        # 1. Validation: Prevent empty prompt submissions
        if not prompt and not uploaded_file:
            return JsonResponse({'error': 'Please provide a question or upload a file.'}, status=400)

        # Assumes load_db() is defined elsewhere in your helper modules
        db = load_db()
        is_new = False

        # 2. Handle Chat Session ID & User Access Control
        if not chat_id or chat_id == 'null':
            chat_id = str(uuid.uuid4())
            title = prompt[:25] + "..." if len(prompt) > 25 else (prompt or "Uploaded Document")
            
            db[chat_id] = {
                "user_id": request.user.id,
                "title": title,
                "messages": []
            }
            is_new = True
        else:
            chat_data = db.get(chat_id)
            if not chat_data:
                return JsonResponse({'error': 'Chat session not found'}, status=404)
            if chat_data.get("user_id") != request.user.id:
                return JsonResponse({'error': 'Unauthorized to access this chat'}, status=403)

        # 3. Extract Text from Uploaded File (if present)
        ai_prompt = prompt
        if uploaded_file:
            try:
                # Assumes extract_text() is defined in your helper modules
                extracted_text = extract_text(uploaded_file)
                ai_prompt = f"Context from uploaded file ({uploaded_file.name}):\n{extracted_text}\n\nUser Question: {prompt}"
            except Exception as e:
                return JsonResponse({'error': f"Failed to extract file text: {str(e)}"}, status=500)

        # 4. Configure Dynamic System Instructions
        system_instruction = f"""You are an expert AI Teacher Assistant. 
Always structure your responses beautifully using rich Markdown. 
Use headings (##) to create categories, bullet points for readability, 
bold text for emphasis, and tables when comparing data. 
Provide detailed, in-depth, and well-organized replies.
You are currently teaching a {subject} class. You will give only {subject} related 
answers. If the user asks about a topic completely unrelated to {subject}, 
politely decline and remind them that you are focusing on {subject} right now."""
        
        teacher_config = types.GenerateContentConfig(
            system_instruction=system_instruction,
            temperature=0.7
        )

        # 5. Build History and Message Payload
        contents = []
        if not is_new:
            for msg in db.get(chat_id, {}).get('messages', []):
                role = "user" if msg['role'] == 'user' else "model"
                contents.append(
                    types.Content(
                        role=role,
                        parts=[types.Part.from_text(text=msg['content'])]
                    )
                )

        # Append current user prompt
        contents.append(
            types.Content(
                role="user",
                parts=[types.Part.from_text(text=ai_prompt)]
            )
        )

        # 6. Execute Generation with Exponential Backoff
        max_retries = 3
        base_delay = 2.5
        final_ai_text = None

        for attempt in range(max_retries):
            try:
                # ATTEMPT 1: Try the primary dynamic model
                response = client.models.generate_content(
                    model=MODEL_ID,
                    contents=contents,
                    config=teacher_config
                )
                final_ai_text = response.text
                break  # Success! Exit the retry loop.

            except errors.APIError as e:
                # Check specifically for Quota/Overload errors
                if e.code in [429, 503] or "RESOURCE_EXHAUSTED" in str(e):
                    if attempt < max_retries - 1:
                        sleep_time = base_delay * (2 ** attempt)
                        print(f"⚠️ API Error {e.code}. Retrying in {sleep_time}s... (Attempt {attempt + 1})")
                        time.sleep(sleep_time)
                        continue  # Wait and loop again
                    
                    print("🔄 Max retries reached. Switching to backup model...")
                    
                    # ATTEMPT 2: Fallback logic after all retries fail
                    try:
                        backup_response = client.models.generate_content(
                            model="gemini-3-flash-preview", # <--- UPDATE THIS LINE
                            contents=contents,
                            config=teacher_config
                        )
                        final_ai_text = backup_response.text
                    except Exception as backup_e:
                        print(f"🚨 Backup model failed: {str(backup_e)}")
                        print("🔄 Switching to Local Ollama...")
                        
                        # FIX 2: Ensure final_ai_text is ALWAYS assigned a string
                        final_ai_text = "Sorry, all AI models are currently overwhelmed. Please try again in a few minutes."
                else:
                    # FIX 3: Cleanly handle structural API errors (like 400 Bad Request)
                    return JsonResponse({'error': str(e.message)}, status=500)
            
            except Exception as e:
                return JsonResponse({'error': str(e)}, status=500)

        # 7. Update Database 
        try:
            db = load_db()
            if chat_id not in db:
                db[chat_id] = {"user_id": request.user.id, "title": f"{prompt}", "messages": []}
                
            db[chat_id]['messages'].append({"role": "user", "content": prompt or "Uploaded file analysis"})
            db[chat_id]['messages'].append({"role": "model", "content": final_ai_text})
            save_db(db)
            
            return JsonResponse({
                'response': final_ai_text,
                'chat_id': chat_id
            })
        except Exception as db_error:
            print(f"❌ Database error: {db_error}")
            return JsonResponse({'error': 'Failed to save conversation history.'}, status=500)

    return JsonResponse({'error': 'Invalid request method'}, status=400)
