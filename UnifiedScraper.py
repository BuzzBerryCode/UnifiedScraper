import google.generativeai as genai
import requests
import re
import pandas as pd
from supabase import create_client, Client
from datetime import datetime, timedelta
import os
from urllib.parse import urlparse
import mimetypes
import asyncio
import traceback
from tqdm import tqdm
import pillow_heif
from PIL import Image
import io
from typing import Optional

# ==============================================================================
# --- INITIALIZATION ---
# ==============================================================================

# Initialize Gemini AI
GEMINI_API_KEY = "AIzaSyBYRd9lJTe1mRgJLhpbp39butQbXDgBBMw"
genai.configure(api_key=GEMINI_API_KEY)
gemini_model = genai.GenerativeModel('gemini-1.5-flash')

# Initialize Supabase client
SUPABASE_URL = "https://unovwhgnwenxbyvpevcz.supabase.co"
SUPABASE_KEY = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6InVub3Z3aGdud2VueGJ5dnBldmN6Iiwicm9sZSI6InNlcnZpY2Vfcm9sZSIsImlhdCI6MTc1MjEzNjU0MCwiZXhwIjoyMDY3NzEyNTQwfQ.bqXWKTR64TRARH2VOrjiQdPnQ7W-8EGJp5RIi7yFmck"
supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)

# ScrapeCreators API Key
SCRAPECREATORS_API_KEY = "wjhGgI14NjNMUuXA92YWXjojozF2"

# --- Constants ---
BUCKET_NAME = "post-media"
MAX_RECENT_POSTS = 4
PRESET_TRADING_NICHES = [
    "Forex Trading", "Stock Market", "Options Trading", "Futures Trading",
    "Crypto Trading", "Technical Analysis", "Fundamental Analysis",
    "Trading Education", "Trading Signals Provider", "General Trading", "Non-Trading"
]
PRESET_CRYPTO_TRADING_NICHES = [
    "Altcoins", "DeFi", "NFTs", "Crypto Airdrops", "Web3", "Crypto Trading",
    "Crypto News", "Market Analysis", "Meme Coins"
]


# ==============================================================================
# --- HELPER FUNCTIONS (FROM BOTH SCRIPTS) ---
# ==============================================================================

def is_creator_active(recent_posts, days_threshold=45):
    """
    Check if a creator has posted in the last N days.
    
    Args:
        recent_posts: List of post dictionaries with 'created_at' timestamps
        days_threshold: Number of days to check (default: 45)
    
    Returns:
        bool: True if creator has posted within the threshold, False otherwise
    """
    if not recent_posts:
        return False
    
    # Get the most recent post date
    valid_dates = []
    for post in recent_posts:
        if post.get('created_at'):
            try:
                # Parse the ISO format timestamp
                post_date = datetime.fromisoformat(post['created_at'].replace('Z', '+00:00'))
                valid_dates.append(post_date)
            except (ValueError, TypeError):
                continue
    
    if not valid_dates:
        return False
    
    # Get the most recent post date
    most_recent_post = max(valid_dates)
    current_time = datetime.now(most_recent_post.tzinfo) if most_recent_post.tzinfo else datetime.now()
    
    # Calculate the difference
    days_since_last_post = (current_time - most_recent_post).days
    
    print(f"📅 Most recent post: {most_recent_post.strftime('%Y-%m-%d')} ({days_since_last_post} days ago)")
    
    return days_since_last_post <= days_threshold

def convert_heic_bytes_to_jpg(heic_bytes: bytes) -> bytes:
    """Convert HEIC image bytes to JPEG using pillow-heif."""
    heif_file = pillow_heif.read_heif(io.BytesIO(heic_bytes))
    image = Image.frombytes(heif_file.mode, heif_file.size, heif_file.data)
    output = io.BytesIO()
    image.save(output, format="JPEG")
    return output.getvalue()

def download_file(url: str) -> bytes:
    """Download file from URL and return its content as bytes. Converts .heic to .jpg if needed."""
    try:
        response = requests.get(url, timeout=10)
        response.raise_for_status()
        content_type = response.headers.get("Content-Type", "")
        if "heic" in content_type or url.lower().endswith(".heic"):
            print(f"Converting HEIC image to JPEG: {url}")
            return convert_heic_bytes_to_jpg(response.content)
        return response.content
    except requests.RequestException as e:
        print(f"Error downloading {url}: {e}")
        return None
    except Exception as e:
        print(f"Error processing file {url}: {e}")
        return None

def upload_to_supabase_storage(bucket: str, path: str, file_content: bytes, content_type: str = None) -> str:
    """Upload file to Supabase storage and return public URL."""
    try:
        storage_client = supabase.storage.from_(bucket)
        # Normalize path to string without leading slash
        upload_path = str(path or "").lstrip("/")
        if not upload_path:
            raise ValueError("Upload path is empty")
        if not isinstance(file_content, (bytes, bytearray)):
            raise ValueError("file_content must be bytes")
        # Build options in multiple casings for compatibility across client versions
        options_camel = {"upsert": True}
        options_dash = {"x-upsert": True}
        if content_type:
            options_camel["contentType"] = content_type
            options_dash["content-type"] = content_type
        # Prepare a BytesIO with a filename and rewind
        file_obj = io.BytesIO(file_content)
        try:
            file_obj.name = os.path.basename(upload_path) or "upload.bin"
        except Exception:
            pass
        file_obj.seek(0)
        # Try a series of compatible upload signatures
        try:
            # 1) Preferred: positional args with camelCase options
            storage_client.upload(upload_path, file_content, file_options=options_camel)
        except Exception:
            try:
                # 2) Positional with BytesIO
                storage_client.upload(upload_path, file_obj, file_options=options_camel)
            except Exception:
                try:
                    # 3) Keyword args with BytesIO
                    storage_client.upload(file=file_obj, path=upload_path, file_options=options_camel)
                except Exception:
                    try:
                        # 4) Dash-case options variant
                        storage_client.upload(upload_path, file_obj, file_options=options_dash)
                    except Exception:
                        # 5) Minimal: no options
                        storage_client.upload(upload_path, file_obj)
        return storage_client.get_public_url(upload_path)
    except Exception as e:
        print(f"Error uploading to Supabase storage: {e}")
        return None

def get_file_extension_and_type(url: str) -> tuple:
    """Extract file extension and content type from URL."""
    parsed = urlparse(url)
    path = parsed.path
    ext = os.path.splitext(path)[1]
    if not ext:
        ext = '.mp4' if 'video' in path.lower() else '.jpg'
    content_type, _ = mimetypes.guess_type(url)
    if not content_type:
        content_type = 'video/mp4' if ext == '.mp4' else 'image/jpeg'
    return ext, content_type

def clean_handle(handle: str) -> str:
    """Clean the handle to be used as a folder name."""
    return handle.replace('/', '_').replace('\\', '_').strip()

def insert_sponsored_posts(creator_id: str, creator_handle: str, recent_posts: list):
    """Insert sponsored posts into the sponsored_posts table using AI-enhanced detection."""
    sponsored_posts_data = []
    
    for post in recent_posts:
        # Use the AI-enhanced partnership detection result
        if post.get("is_paid_partnership", False):
            # Get essential data only
            likes = post.get("likes", 0) or 0
            comments = post.get("comments", 0) or 0
            brand_tags = post.get("brand_tags", [])
            partnership_brand = brand_tags[0] if brand_tags else None
            
            sponsored_post = {
                "creator_id": creator_id,
                "creator_handle": creator_handle,
                "caption": post.get("caption", "") or "",
                "likes_count": likes,
                "comments_count": comments,
                "brand_tags": brand_tags,
                "partnership_brand": partnership_brand,
                "created_at": post.get("created_at")
            }
            
            sponsored_posts_data.append(sponsored_post)
    
    # Insert all sponsored posts
    if sponsored_posts_data:
        try:
            supabase.table("sponsored_posts").insert(sponsored_posts_data).execute()
            print(f"✅ Inserted {len(sponsored_posts_data)} AI-detected sponsored posts for creator {creator_handle}")
        except Exception as e:
            print(f"❌ Error inserting sponsored posts for {creator_handle}: {e}")
    else:
        print(f"ℹ️ No sponsored posts found for creator {creator_handle} (using AI detection)")

def delete_inactive_creator(handle: str):
    """
    Delete a creator from the database if they haven't posted in a long time.
    """
    print(f"\n🔄 Checking for inactive creator: {handle}")
    try:
        # Fetch the creator's data
        response = supabase.table("healthwellness").select("*").eq("handle", handle).execute()
        if response.data:
            creator_data = response.data[0]
            print(f"Found creator: {handle}")
            
            # Check if the creator has any posts
            recent_posts_data = supabase.table("healthwellness").select("recent_post_1").eq("handle", handle).execute()
            if recent_posts_data.data and recent_posts_data.data[0].get("recent_post_1"):
                print(f"⚠️ Creator {handle} has recent posts. Skipping deletion.")
                return
            
            # Delete the creator's data
            supabase.table("healthwellness").delete().eq("handle", handle).execute()
            print(f"✅ Deleted inactive creator: {handle}")
        else:
            print(f"ℹ️ Creator {handle} not found in database.")
    except Exception as e:
        print(f"⚠️ Error deleting inactive creator {handle}: {e}")

def extract_hashtags(text):
    if not isinstance(text, str):
        return []
    return re.findall(r"#\w+", text)

def extract_emails(text):
    if not isinstance(text, str):
        return []
    return re.findall(r"\b[\w\.-]+@[\w\.-]+\.\w{2,4}\b", text)

def safe_get(data, keys, default=None):
    """Safely get nested dictionary values"""
    if not isinstance(data, dict):
        return default
    current = data
    for key in keys:
        if isinstance(current, dict) and key in current:
            current = current[key]
        else:
            return default
    return current

def calculate_engagement_rate(likes, comments, followers):
    """Calculate engagement rate percentage"""
    if followers == 0:
        return 0.0
    return round(((likes + comments) / followers) * 100, 2)


# ==============================================================================
# --- MEDIA PROCESSING FUNCTION (COMMON) ---
# ==============================================================================

async def process_creator_media(creator_id: str, handle: str, creator_data: dict):
    """Process media for a single creator. This function is used by both scrapers."""
    clean_handle_name = clean_handle(handle)
    storage_folder = f"{clean_handle_name}/"
    updates = {}
    processed_media = 0

    # Ensure bucket exists
    try:
        supabase.storage.get_bucket(BUCKET_NAME)
    except Exception:
        print(f"Bucket '{BUCKET_NAME}' not found. Creating it...")
        supabase.storage.create_bucket(BUCKET_NAME, {"public": True})

    # Process profile image
    if creator_data.get("profile_image_url"):
        profile_ext, profile_content_type = get_file_extension_and_type(creator_data["profile_image_url"])
        profile_storage_path = f"{storage_folder}profile{profile_ext}"
        
        try:
            existing_files = supabase.storage.from_(BUCKET_NAME).list(storage_folder)
            profile_exists = any(f['name'] == f"profile{profile_ext}" for f in existing_files)
        except Exception as e:
            print(f"⚠️ Error checking existing profile image: {e}")
            profile_exists = False
        
        if not profile_exists:
            profile_content = download_file(creator_data["profile_image_url"])
            if profile_content:
                new_url = upload_to_supabase_storage(BUCKET_NAME, profile_storage_path, profile_content, profile_content_type)
                if new_url:
                    updates["profile_image_url"] = new_url

    # Process recent posts
    for i in range(1, MAX_RECENT_POSTS + 1):
        post_key = f"recent_post_{i}"
        if processed_media >= MAX_RECENT_POSTS:
            break
        post = creator_data.get(post_key)
        if not post or not isinstance(post, dict):
            continue

        post = post.copy()
        # The key for media might be "media_urls" (Insta) or "video_url" (TikTok)
        media_urls = post.get("media_urls") or post.get("video_url")

        if not media_urls:
            continue
        if isinstance(media_urls, str):
            media_urls = [media_urls]
        if not isinstance(media_urls, list):
            continue

        new_media_urls = []
        for media_url in media_urls:
            if processed_media >= MAX_RECENT_POSTS:
                break
            if not (media_url and isinstance(media_url, str) and media_url.startswith("http")):
                continue

            ext, content_type = get_file_extension_and_type(media_url)
            media_storage_path = f"{storage_folder}media_{processed_media + 1}{ext}"
            file_content = download_file(media_url)
            if file_content:
                new_url = upload_to_supabase_storage(BUCKET_NAME, media_storage_path, file_content, content_type)
                if new_url:
                    new_media_urls.append(new_url)
                    processed_media += 1

        if new_media_urls:
            # Update the correct key based on platform
            if "media_urls" in post:
                post["media_urls"] = new_media_urls
            elif "video_url" in post:
                # Keep as a single string if only one URL was processed
                post["video_url"] = new_media_urls[0] if len(new_media_urls) == 1 else new_media_urls
            updates[post_key] = post

    if updates:
        supabase.table("healthwellness").update(updates).eq("id", creator_id).execute()
        print(f"✅ Updated {processed_media} media URLs for creator {handle}")


# ==============================================================================
# --- INSTAGRAM SCRAPER LOGIC (UNCHANGED) ---
# ==============================================================================


# --- Niche Definitions ---
PRESET_HEALTH_WELLNESS_NICHES = [
    "Fitness & Exercise",
    "Nutrition & Diet",
    "Mental Health & Wellness",
    "Yoga & Mindfulness",
    "Personal Training",
    "Health Coaching",
    "Wellness Lifestyle",
    "Holistic Health",
    "Sports & Athletics",
    "General Health & Wellness",
    "Non-Health & Wellness"
]


# --- AI Helper Functions ---
def is_health_wellness_influencer(bio: str, all_captions: list = [], all_hashtags: list = [], username: str = "") -> bool:
    """Uses Gemini AI to decide if a user is a health and wellness influencer with two-tier validation."""
    print("🧠 Determining if user is a health and wellness influencer...")

    # First tier: Check username and bio only
    print("🔍 Tier 1: Analyzing username and bio...")
    tier1_prompt = f"""
    You are an AI that classifies social media users. Analyze the following Instagram username and bio to determine if the user is likely a **health and wellness influencer**.

    CRITERIA:
    - If they mention fitness, nutrition, mental health, wellness, healthy lifestyle, workout, diet, mindfulness, meditation, yoga, personal training, health coaching, or wellness-related topics — classify as a health and wellness influencer.
    - Only use the username and bio for this decision.
    - Be confident in your assessment. If it's clearly a health/wellness account, respond "Yes". If it's clearly not, respond "No". If uncertain, respond "Uncertain".

    Respond with ONLY one word: "Yes", "No", or "Uncertain".

    USERNAME: {username}
    BIO: {bio}
    """

    try:
        tier1_response = gemini_model.generate_content(tier1_prompt)
        tier1_answer = tier1_response.text.strip().lower()
        
        if "yes" in tier1_answer:
            print(f"✅ Tier 1 result: CLEARLY Health & Wellness Influencer (based on username/bio)")
            return True
        else:
            # Proceed to Tier 2 for both "No" and "Uncertain" cases
            if "no" in tier1_answer:
                print(f"❌ Tier 1 result: Not Health & Wellness Influencer (based on username/bio) - Proceeding to Tier 2 for additional validation")
            else:
                print(f"❓ Tier 1 result: UNCERTAIN (based on username/bio) - Proceeding to Tier 2 analysis")
            
            # Second tier: Check captions and hashtags for additional validation
            print("🔍 Tier 2: Analyzing post captions and hashtags for additional validation...")
            
            # Prepare captions text
            captions_text = "\n".join([f"Post {i+1}: {caption}" for i, caption in enumerate(all_captions[:5])]) if all_captions else "No post captions available"
            
            # Prepare hashtags text
            hashtags_text = ", ".join(all_hashtags[:20]) if all_hashtags else "No hashtags available"

            tier2_prompt = f"""
            You are an AI that classifies social media users. The username and bio analysis suggested this user is NOT a health and wellness influencer, but we need additional validation by analyzing their post captions and hashtags.

    CRITERIA:
            - If they mention fitness, nutrition, mental health, wellness, healthy lifestyle, workout, diet, mindfulness, meditation, yoga, personal training, health coaching, or wellness-related topics — classify as a health and wellness influencer.
            - Look for consistent patterns in their post content and hashtags.
            - Consider the overall theme and focus of their content.
            - Be thorough in your analysis as this is a secondary validation step.

    Respond with ONLY one word: "Yes" or "No".

    USERNAME: {username}
    BIO: {bio}
            
            RECENT POST CAPTIONS:
            {captions_text}
            
            HASHTAGS USED:
            {hashtags_text}
            """

            tier2_response = gemini_model.generate_content(tier2_prompt)
            tier2_answer = tier2_response.text.strip().lower()
            decision = "yes" in tier2_answer
            print(f"🤖 Tier 2 result: {'Health & Wellness Influencer' if decision else 'Not a Health & Wellness Influencer'} (based on captions/hashtags)")
        return decision
            
    except Exception as e:
        print(f"⚠️ Error determining influencer type: {e}")
        return False

def predict_secondary_niche(all_hashtags, bio, all_tagged_users):
    """Predict secondary health and wellness niche using Gemini AI."""
    print("🔮 Predicting secondary health and wellness niche...")
    unique_hashtags = list(set(all_hashtags))
    unique_tagged_users = list(set(all_tagged_users))
    
    prompt = f"""
    You are an AI system that classifies Instagram accounts based on their health and wellness content.
    
    Your task is to predict the **most appropriate** niche for the user within the health and wellness space.
    Analyze the following:
    1. Bio content
    2. All hashtags used
    3. All users/brands tagged in posts

    Choose **one niche** from the list below that best describes this user:
    {PRESET_HEALTH_WELLNESS_NICHES}

    BIO: "{bio}"
    HASHTAGS: {unique_hashtags}
    TAGGED USERS: {unique_tagged_users}

    Instructions:
    - Only return ONE niche from the preset list (exact wording).
    - Choose based on the dominant pattern.
    - If health/wellness-related but no clear match, return "General Health & Wellness".
    - If not health/wellness-related at all, return "Non-Health & Wellness".
    """

    try:
        response = gemini_model.generate_content(prompt)
        niche = response.text.strip()
        print(f"✅ Predicted health and wellness niche: {niche}")
        return niche if niche in PRESET_HEALTH_WELLNESS_NICHES else "General Health & Wellness"
    except Exception as e:
        print(f"⚠️ Niche prediction failed: {str(e)}")
        return "General Health & Wellness"



def predict_freeform_location_instagram(all_captions, bio, all_locations):
    print("🌍 Predicting location for Instagram...")
    location_text = "\n".join([f"- {loc['name']} (Address: {loc.get('address', 'N/A')}, City: {loc.get('city', 'N/A')}" for loc in all_locations if loc is not None]) if all_locations else "No location tags in posts"
    combined_captions = "\n".join([f"Post {i+1}: {caption}" for i, caption in enumerate(all_captions)])
    prompt = f"""
        You are an AI agent that specializes in user profiling. Based on the following Instagram bio,
        all post captions, and location tags from their posts, predict the most likely location
        (city and country) where the user is based. Be specific and follow the priority order below:
        PRIORITY ORDER:
        1. Highest priority: Location explicitly mentioned in the BIO.
        2. If not found in bio, use LOCATION TAGS from posts (most frequent or recent).
        3. If not found in location tags, use cues from POST CAPTIONS (e.g., place names, cultural references).
        4. If no location is clearly identifiable, return "Global".
        BIO:
        {bio}
        ALL POST CAPTIONS:
        {combined_captions}
        LOCATION TAGS FROM POSTS:
        {location_text}
        Return ONLY the most relevant location in "City, Country" format. No explanations.
        Example: "Paris, France" or "Global" if uncertain.
    """
    try:
        response = gemini_model.generate_content(prompt)
        location = response.text.strip()
        print(f"✅ Predicted location: {location}")
        return location
    except Exception as e:
        print(f"⚠️ Location prediction failed: {str(e)}")
        return None

def get_bio_urls(user_data):
    bio_urls = []
    if user_data.get("bio_links"):
        for link in user_data["bio_links"]:
            if link.get("url"):
                bio_urls.append(link["url"])
    if user_data.get("external_url"):
        bio_urls.append(user_data["external_url"])
    return bio_urls


def predict_freeform_location_tiktok(all_captions, bio, region):
    """Predicts location for a TikTok user using Gemini AI."""
    print("🌍 Predicting location for TikTok...")
    
    # Combine the first few captions to provide context to the AI
    combined_captions = "\n".join(all_captions[:5])
    
    prompt = f"""
    You are an AI that profiles social media users. Predict the most likely location 
    (City, Country) for the user based on the data below.

    Follow this priority:
    1.  The user's self-selected Profile Region (highest priority).
    2.  Any location mentioned in their Bio.
    3.  Hints from their recent Post Captions.
    4.  If no location can be determined, return "Global".

    DATA:
    - Profile Region: "{region}"
    - Bio: "{bio}"
    - Post Captions: "{combined_captions}"

    RESPONSE FORMAT:
    Return ONLY the location (e.g., "Dubai, UAE" or "Global"). Do not add any explanation.
    """
    try:
        response = gemini_model.generate_content(prompt)
        return response.text.strip()
    except Exception as e:
        print(f"⚠️ Location prediction failed: {str(e)}")
        return "Global"

def detect_brand_partnership_gemini(caption, hashtags, brand_tags, platform="Instagram"):
    """Use Gemini AI to detect if a post is a brand partnership based on content analysis."""
    print("🤖 Analyzing post for brand partnership using Gemini AI...")
    
    # Prepare hashtags and brand tags as strings
    hashtags_text = ", ".join(hashtags) if hashtags else "None"
    brand_tags_text = ", ".join(brand_tags) if brand_tags else "None"
    
    # Step 1: First check if any tagged profiles are brands
    if brand_tags:
        print("🔍 Step 1: Checking if tagged profiles are brands...")
        brand_check_prompt = f"""
        You are an AI that identifies brand accounts on social media platforms.
        
        Analyze the following tagged usernames to determine if they belong to brands or businesses:
        
        TAGGED USERNAMES: {brand_tags_text}
        
        Consider these indicators of brand accounts:
        - Company names or brand names
        - Business-related usernames
        - Product or service names
        - Commercial entities
        - Organizations or corporations
        
        Respond with ONLY one word: "Yes" if any of the tagged usernames appear to be brands, or "No" if none appear to be brands.
        """
        
        try:
            brand_response = gemini_model.generate_content(brand_check_prompt)
            brand_result = brand_response.text.strip().lower()
            is_brand_tagged = "yes" in brand_result
            
            if is_brand_tagged:
                print(f"✅ Brand Detection: Brand account(s) detected in tags - Likely partnership")
                return True
            else:
                print(f"ℹ️ Brand Detection: No brand accounts detected in tags - Proceeding to content analysis")
        except Exception as e:
            print(f"⚠️ Brand detection failed: {str(e)} - Proceeding to content analysis")
    
    # Step 2: If no brands detected in tags, analyze caption and hashtags
    print("🔍 Step 2: Analyzing caption and hashtags for partnership indicators...")
    
    prompt = f"""
    You are an AI that analyzes social media posts to detect brand partnerships and sponsored content.
    
    Since no brand accounts were detected in the tagged usernames, analyze the following {platform} post content to determine if this is a brand partnership/sponsored post:
    
    POST CAPTION: "{caption}"
    HASHTAGS: {hashtags_text}
    
    Look for indicators of brand partnerships such as:
    - Explicit mentions of partnerships, sponsorships, or collaborations
    - Brand-specific hashtags (e.g., #ad, #sponsored, #partnership, #collab, #gifted, #pr)
    - Promotional language or call-to-actions
    - Brand mentions in captions
    - Commercial intent or product promotion
    - Disclosure language (e.g., "thanks to", "gifted by", "in partnership with", "collaboration with")
    - Product reviews or recommendations
    - Discount codes or affiliate links
    
    Respond with ONLY one word: "Yes" if this appears to be a brand partnership, or "No" if it doesn't.
    Be thorough but not overly sensitive - focus on clear commercial intent or explicit partnership indicators.
    """
    
    try:
        response = gemini_model.generate_content(prompt)
        result = response.text.strip().lower()
        is_partnership = "yes" in result
        print(f"✅ AI Partnership Detection: {'Brand Partnership Detected' if is_partnership else 'Not a Brand Partnership'}")
        return is_partnership
    except Exception as e:
        print(f"⚠️ AI partnership detection failed: {str(e)}")
        return False



def process_instagram_user(username_input, platform="Instagram"):
    """Process a single Instagram username"""
    username_input = username_input.strip().lstrip("@")
    print(f"\n{'='*50}")
    print(f"🔄 Processing: @{username_input}")
    print(f"{'='*50}")
    
    print("\n📡 Fetching profile data from ScrapeCreators API...")
    profile_url = f"https://api.scrapecreators.com/v1/instagram/profile?handle={username_input}"
    headers = {"x-api-key": SCRAPECREATORS_API_KEY}
    response = requests.get(profile_url, headers=headers)

    if response.status_code != 200:
        print(f"❌ Failed to fetch profile data: {response.status_code}")
        return None

    try:
        data_response = response.json()
        data = data_response["data"]["user"]

        full_name = data.get("full_name")
        bio = data.get("biography")
        avatar_url = data.get("profile_pic_url_hd")
        profile_link = f"https://instagram.com/{username_input}"
        category = data.get("category_name")
        followers = data.get("edge_followed_by", {}).get("count", 0)
        following = data.get("edge_follow", {}).get("count", 0)
        emails_in_bio = extract_emails(bio)
        bio_urls = get_bio_urls(data)

        print("\n🧑 Profile Info:")
        print(f"Username      : {username_input}")
        print(f"Full Name     : {full_name}")
        print(f"Bio           : {bio}")
        print(f"Emails in Bio : {', '.join(emails_in_bio) if emails_in_bio else 'None'}")
        print(f"Followers     : {followers}")
        print(f"Bio URLs  : {', '.join(bio_urls) if bio_urls else 'None'}")
        print(f"Following     : {following}")
        print(f"Profile Pic   : {avatar_url}")
        print(f"Profile URL   : {profile_link}")
        print(f"Category      : {category}")

    except Exception as e:
        print("❌ Error parsing ScrapeCreators profile data:", str(e))
        return None

    print(f"Category      : {category}")

    # Check follower count threshold
    if followers < 10_000:
        print(f"🚫 Skipping: Follower count {followers} below 10k minimum.")
        return None

    print("\n📡 Fetching post data from ScrapeCreators API...")
    scrapecreators_url = f"https://api.scrapecreators.com/v2/instagram/user/posts?handle={username_input}"
    posts_response = requests.get(scrapecreators_url, headers={"x-api-key": SCRAPECREATORS_API_KEY})

    if posts_response.status_code != 200:
        print(f"❌ Failed to fetch post data: {posts_response.status_code}")
        return None

    try:
        posts_data = posts_response.json().get("items", [])
        likes_list, comments_list, views_list = [], [], []
        all_hashtags, tagged_users, recent_posts, past_ad_placements, all_captions, all_locations, all_tagged_users_in_posts = [], [], [], [], [], [], []
        hidden_likes_count = 0

        print(f"\n📮 Found {len(posts_data)} posts. Analyzing first 12 posts...")

        for idx, post in enumerate(posts_data[:12], start=1):
            # Debug: Print all available fields in the first post
            if idx == 1:
                print(f"   Available post fields: {list(post.keys())}")
            
            caption_obj = post.get("caption", {})
            caption = caption_obj.get("text", "") if isinstance(caption_obj, dict) else str(caption_obj)
            all_captions.append(caption)
            usertags = post.get("usertags", {}).get("in", [])
            brand_usernames = [tag.get("user", {}).get("username") for tag in usertags if tag.get("user", {}).get("username")]
            all_tagged_users_in_posts.extend(brand_usernames)
        
            is_paid_partnership = post.get("is_paid_partnership", False)
            
            # Ensure hashtags are available before AI detection
            hashtags = extract_hashtags(caption)
            
            # Use AI to detect brand partnerships based on content analysis
            ai_partnership_detection = detect_brand_partnership_gemini(
                caption=caption,
                hashtags=hashtags,
                brand_tags=brand_usernames,
                platform=platform
            )
            
            # Combine API detection with AI detection (either can indicate partnership)
            is_sponsored_post = is_paid_partnership or ai_partnership_detection
            
            if is_sponsored_post and brand_usernames:
                past_ad_placements.extend(brand_usernames)
            
            like_hidden = post.get("like_and_view_counts_disabled", True)
            likes = post.get("like_count") if not like_hidden else None
            if not like_hidden:
                likes_list.append(likes or 0)

            comments = post.get("comment_count")
            comments_list.append(comments or 0)
            
            play_count = post.get("play_count")
            if play_count is not None:
                views_list.append(play_count)

            is_video = post.get("media_type") in [2, 8]
            is_carousel = post.get("carousel_media_count", 0) > 0
            
            location = post.get("location", {})
            location_info = { "name": location.get("name"), "id": location.get("id"), "slug": location.get("slug"), "address": location.get("address"), "city": location.get("city") } if location.get("name") else None
            if location_info:
                all_locations.append(location_info)
            
            # Handle timestamp conversion - check multiple possible field names
            timestamp = (post.get("taken_at_timestamp") or 
                        post.get("created_at") or 
                        post.get("timestamp") or
                        post.get("taken_at") or
                        post.get("date") or
                        post.get("published_at"))
            created_at = None
            
            # Debug: Print available timestamp fields
            print(f"   Timestamp fields: taken_at_timestamp={post.get('taken_at_timestamp')}, created_at={post.get('created_at')}, timestamp={post.get('timestamp')}, taken_at={post.get('taken_at')}, date={post.get('date')}, published_at={post.get('published_at')}")
            
            if timestamp:
                try:
                    # Convert Unix timestamp to ISO format
                    if isinstance(timestamp, (int, float)):
                        created_at = datetime.fromtimestamp(timestamp).isoformat()
                        print(f"   Converted timestamp: {created_at}")
                    elif isinstance(timestamp, str):
                        # If it's already a string, try to parse it
                        created_at = timestamp
                        print(f"   Using string timestamp: {created_at}")
                except (ValueError, TypeError, OSError) as e:
                    print(f"⚠️ Error converting timestamp {timestamp}: {e}")
                    created_at = None
            else:
                print(f"   No timestamp found in post data")
            
            media_urls = []
            if is_carousel:
                carousel_media = post.get("carousel_media", [])
                if carousel_media:
                    first_media = carousel_media[0]
                    if first_media.get("media_type") == 2:
                        video_versions = first_media.get("video_versions", [])
                        if video_versions:
                            media_urls.append(video_versions[0].get("url"))
                        else:
                            media_urls.append(first_media.get("display_uri"))
                    else:
                        image_versions = first_media.get("image_versions2", {}).get("candidates", [])
                        if image_versions:
                            media_urls.append(image_versions[0].get("url"))
                        else:
                            media_urls.append(first_media.getk("display_uri"))

            else:
                if is_video:
                    media_urls = post.get("image_versions2", {}) \
                        .get("additional_candidates", {}) \
                        .get("igtv_first_frame", {}) \
                        .get("url")
                    
            
            hashtags = extract_hashtags(caption)
            all_hashtags.extend(hashtags)
            tagged_users.extend(brand_usernames)

            post_data = {
                "caption": caption,
                "likes": likes,
                "comments": comments,
                "views": play_count,
                "is_video": is_video,
                "is_carousel": is_carousel,
                "media_urls": media_urls,
                "hashtags": hashtags,
                "brand_tags": brand_usernames,
                "is_paid_partnership": is_sponsored_post,  # Use combined detection result
                "like_hidden": like_hidden,
                "location": location_info,
                "created_at": created_at
            }
            recent_posts.append(post_data)

            print(f"\n📸 Post {idx}:")
            print(f"Type           : {'Video' if is_video else 'Image'}{' (Carousel)' if is_carousel else ''}")
            print(f"Likes          : {likes if not like_hidden else 'Hidden'}")
            print(f"Comments       : {comments}")
            print(f"Views          : {play_count if is_video else 'N/A'}")
            print(f"Brand Tags     : {', '.join(brand_usernames) if brand_usernames else 'None'}")
            print(f"Paid Partner   : {'Yes' if is_sponsored_post else 'No'}")
            print(f"Hashtags       : {', '.join(hashtags)}")
            print(f"Location       : {location_info['name'] if location_info and location_info.get('name') else 'None'}")
            print(f"Caption Preview: {caption[:100]}{'...' if len(caption) > 100 else ''}")


        likes_for_calc = [l for l in likes_list[3:12] if l is not None]
        comments_for_calc = [c for c in comments_list[3:12] if c is not None]
        views_for_calc = [v for v in views_list[3:12] if v is not None]


        avg_likes = sum(likes_list) // len(likes_list) if likes_list else 0
        avg_comments = sum(comments_list) // len(comments_list) if comments_list else 0
        avg_views = sum(views_list) // len(views_list) if views_list else 0
        total_likes = sum(likes_list)
        total_comments = sum(comments_list)
        engagement_rate = round(((total_likes + total_comments) / followers) * 100, 2) if followers else 0

        likes_data = {
            "avg_value": avg_likes,
            "hidden_likes_count": hidden_likes_count,
        }

        print("\n📊 Aggregated Stats:")
        print(f"Average Likes    : {avg_likes}", end="")
        if hidden_likes_count > 0:
            if hidden_likes_count > 6:
                print(f" (Most post likes are hidden; {hidden_likes_count} posts with hidden likes)")
            else:
                print(f" (A few post likes are hidden; {hidden_likes_count} posts with hidden likes)")
        else:
            print()
        print(f"Average Comments : {avg_comments}")
        print(f"Average Views    : {avg_views}")
        print(f"Engagement Rate  : {engagement_rate}%")
        print(f"Total Hashtags   : {len(set(all_hashtags))} unique")
        print(f"Brand Tags       : {len(set(tagged_users))} unique")
        print(f"Past Ad Partners : {len(set(past_ad_placements))}")

        # Check if user is health and wellness influencer using all available data
        is_health_wellness = is_health_wellness_influencer(
            bio=bio or "", 
            all_captions=all_captions, 
            all_hashtags=all_hashtags, 
            username=username_input
        )
        if not is_health_wellness:
            print("🚫 Skipping: User not identified as health and wellness influencer based on comprehensive analysis.")
            return None

        secondary_niche = predict_secondary_niche(all_hashtags, bio, all_tagged_users_in_posts)
        
        location = predict_freeform_location_instagram(all_captions, bio, all_locations)

        influencer_data = {
            "handle": username_input,
            "display_name": full_name or "",
            "profile_url": profile_link or "",
            "profile_image_url": avatar_url or "",
            "bio": bio or "",
            "platform": "Instagram",
            "primary_niche": "Health & Wellness",
            "secondary_niche": secondary_niche,
            "locationRegion": location,  # Using locationRegion as per schema
            "followers_count": followers or 0,
            "average_views": avg_views or 0,
            "average_comments": avg_comments or 0,
            "engagement_rate": float(engagement_rate) if engagement_rate else 0.0,
            "hashtags": list(set(all_hashtags)) if all_hashtags else [],
            "email": emails_in_bio[0] if emails_in_bio else None,
            "past_ad_placements": list(set(past_ad_placements)) if past_ad_placements else [],
            "average_likes": likes_data,
            "brand_tags": list(set(tagged_users)) if tagged_users else [],
            "bio_links": bio_urls,
            "followers_change": 0,  # Default value
            "followers_change_type": "zero",  # Default value
            "engagement_rate_change": 0,  # Default value
            "engagement_rate_change_type": "zero",  # Default value
            "average_views_change": 0,  # Default value
            "average_views_change_type": "zero",  # Default value
            "average_likes_change": 0,  # Default value
            "average_likes_change_type": "zero",  # Default value
            "average_comments_change": 0,  # Default value
            "average_comments_change_type": "zero",  # Default value
            "buzz_score": 0,  # Default value
            "location": location  # Keep both location and locationRegion for compatibility
        }

        for i in range(min(12, len(recent_posts))):
            post = recent_posts[i]
            influencer_data[f"recent_post_{i+1}"] = {
                "caption": post.get("caption", "") or "",
                "likes": post.get("likes", 0) or 0,
                "comments": post.get("comments", 0) or 0,
                "views": post.get("views", 0) or 0,
                "is_video": bool(post.get("is_video", False)),
                "is_carousel": bool(post.get("is_carousel", False)),
                "media_urls": post.get("media_urls", []) or [],
                "hashtags": post.get("hashtags", []) or [],
                "brand_tags": post.get("brand_tags", []) or [],
                "is_paid_partnership": bool(post.get("is_paid_partnership", False)),
                "like_hidden": bool(post.get("like_hidden", False)),
                "location": post.get("location"),
                "created_at": post.get("created_at")
            }

        # Check if creator has posted in the last 45 days
        print("\n📅 Checking creator activity...")
        if not is_creator_active(recent_posts, days_threshold=45):
            print(f"🚫 Skipping @{username_input}: No posts in the last 45 days")
            return {'skipped': True}

        print("\n💾 Preparing to save data to Supabase...")
        try:
            # First insert the basic data to get the ID
            insert_response = supabase.table("healthwellness").insert(influencer_data).execute()
            
            if hasattr(insert_response, 'error') and insert_response.error:
                print(f"❌ Error inserting into Supabase: {insert_response.error}")
                return None
            else:
                print("\n✅ Successfully saved influencer data to Supabase!")
                print(f"Past Ad Placements: {', '.join(past_ad_placements) if past_ad_placements else 'None found'}")
                
                # Get the inserted ID from the response
                if hasattr(insert_response, 'data') and insert_response.data:
                    inserted_data = insert_response.data[0] if isinstance(insert_response.data, list) else insert_response.data
                    creator_id = inserted_data.get('id')
                    
                    if creator_id:
                        print("\n⬇️ Starting media download and upload process...")
                        try:
                            # Ensure bucket exists
                            try:
                                supabase.storage.get_bucket(BUCKET_NAME)
                            except:
                                supabase.storage.create_bucket(BUCKET_NAME, {"public": True})
                            
                            # Process media for this creator
                            asyncio.create_task(process_creator_media(creator_id, username_input, influencer_data))
                            
                            # Insert sponsored posts into separate table
                            print("\n📝 Processing sponsored posts...")
                            insert_sponsored_posts(creator_id, username_input, recent_posts)
                            
                        except Exception as media_error:
                            print(f"⚠️ Media processing error: {str(media_error)}")
                    
                return influencer_data
        except Exception as e:
            print(f"❌ Supabase insertion error: {str(e)}")
            return None
        
    except Exception as e:
        print("❌ Error parsing ScrapeCreators post data:", e)
        traceback.print_exc()
        return None


# ==============================================================================
# --- TIKTOK SCRAPER LOGIC (UNCHANGED) ---
# ==============================================================================

def process_tiktok_account(username, api_key, platform="TikTok"):
    """Process a single TikTok account with health and wellness validation."""
    print(f"\n{'='*50}")
    print(f"🔄 Processing: @{username}")
    print(f"{'='*50}")

    api_url = f"https://api.scrapecreators.com/v3/tiktok/profile/videos?handle={username}"
    headers = {"x-api-key": api_key}
    response = requests.get(api_url, headers=headers)

    if response.status_code != 200:
        print(f"❌ Failed to fetch data: {response.status_code}")
        return None

    posts = safe_get(response.json(), ['aweme_list'], [])
    if not posts:
        print("❌ No posts found for this account")
        return None

    user_info = safe_get(posts[0], ['author'], {})
    bio = safe_get(user_info, ['signature'], '')
    followers = user_info.get('follower_count', 0)
    display_name = user_info.get('nickname', '')
    avatar_url = user_info.get('avatar_thumb', {}).get('url_list', [''])[0]
    profile_url = f"https://www.tiktok.com/@{user_info.get('unique_id', '')}"
    region = posts[0].get('region', "Global")
    
    # Extract emails from bio
    emails_in_bio = extract_emails(bio)
    
    print("\n🧑 Profile Info:")
    print(f"Username      : {username}")
    print(f"Display Name  : {display_name}")
    print(f"Bio           : {bio}")
    print(f"Emails in Bio : {', '.join(emails_in_bio) if emails_in_bio else 'None'}")
    print(f"Followers     : {followers}")
    print(f"Profile Pic   : {avatar_url}")
    print(f"Profile URL   : {profile_url}")
    print(f"Region        : {region}")

    if followers < 10000:
        print(f"🚫 Skipping: Follower count {followers} below 10k minimum.")
        return None

    # Process TikTok posts to get captions and hashtags for health and wellness classification
    likes_list, comments_list, views_list, all_hashtags, all_tagged_users, recent_posts, past_ad_placements, all_captions = [], [], [], [], [], [], [], []
    all_tagged_users_in_posts = []

    print(f"\n📮 Found {len(posts)} posts. Analyzing first 12 posts...")

    for idx, post in enumerate(posts[:12], start=1):
        # Debug: Print all available fields in the first post
        if idx == 1:
            print(f"   Available post fields: {list(post.keys())}")
        
        caption = post.get('desc', '')
        stats = post.get('statistics', {})
        likes = stats.get('digg_count', 0)
        comments = stats.get('comment_count', 0)
        views = stats.get('play_count', 0)
        hashtags = [tag.lower() for tag in re.findall(r"#(\w+)", caption or "")]
        tagged_users = re.findall(r"@(\w+)", caption or "")
        video_url = post.get('video', {}).get('ai_dynamic_cover', {}).get('url_list', [''])[0]
        
        all_tagged_users_in_posts.extend(tagged_users)
        all_hashtags.extend(hashtags)
        all_tagged_users.extend(tagged_users)
        all_captions.append(caption)

        is_paid_partnership = post.get("commerce_info", {}).get("bc_label_test_text", "") == "Paid partnership"
        
        # Use AI to detect brand partnerships based on content analysis
        ai_partnership_detection = detect_brand_partnership_gemini(
            caption=caption,
            hashtags=hashtags,
            brand_tags=tagged_users,
            platform=platform
        )
        
        # Combine API detection with AI detection (either can indicate partnership)
        is_sponsored_post = is_paid_partnership or ai_partnership_detection
        
        if is_sponsored_post and tagged_users:
            past_ad_placements.extend(tagged_users)

        # Extract TikTok posting time
        created_at = None
        create_time = post.get('create_time')
        if create_time:
            try:
                created_at = datetime.fromtimestamp(create_time).isoformat()
                print(f"   Converted timestamp: {created_at}")
            except (ValueError, TypeError):
                created_at = None
        else:
            print(f"   No timestamp found in post data")

        likes_list.append(likes)
        comments_list.append(comments)
        views_list.append(views)

        recent_posts.append({
            "caption": caption, "likes": likes, "comments": comments, "views": views,
            "hashtags": hashtags, "tagged_users": tagged_users, "video_url": video_url,
            "is_paid_partnership": is_sponsored_post,  # Use combined detection result
            "is_video": True, "is_carousel": False, "created_at": created_at
        })

        print(f"\n📸 Post {idx}:")
        print(f"Type           : Video")
        print(f"Likes          : {likes}")
        print(f"Comments       : {comments}")
        print(f"Views          : {views}")
        print(f"Brand Tags     : {', '.join(tagged_users) if tagged_users else 'None'}")
        print(f"Paid Partner   : {'Yes' if is_sponsored_post else 'No'}")
        print(f"Hashtags       : {', '.join(hashtags)}")
        print(f"Caption Preview: {caption[:100]}{'...' if len(caption) > 100 else ''}")

    # Check if user is health and wellness influencer using all available data
    is_health_wellness = is_health_wellness_influencer(
        bio=bio or "", 
        all_captions=all_captions, 
        all_hashtags=all_hashtags, 
        username=username
    )
    if not is_health_wellness:
        print("🚫 Skipping: User not identified as health and wellness influencer based on comprehensive analysis.")
        return None

    # Calculate statistics using all posts (like Instagram)
    avg_likes = sum(likes_list) // len(likes_list) if likes_list else 0
    avg_comments = sum(comments_list) // len(comments_list) if comments_list else 0
    avg_views = sum(views_list) // len(views_list) if views_list else 0
    total_likes = sum(likes_list)
    total_comments = sum(comments_list)
    engagement_rate = round(((total_likes + total_comments) / followers) * 100, 2) if followers else 0

    likes_data = {
        "avg_value": avg_likes,
        "hidden_likes_count": 0,  # TikTok doesn't have hidden likes
    }

    print("\n📊 Aggregated Stats:")
    print(f"Average Likes    : {avg_likes}")
    print(f"Average Comments : {avg_comments}")
    print(f"Average Views    : {avg_views}")
    print(f"Engagement Rate  : {engagement_rate}%")
    print(f"Total Hashtags   : {len(set(all_hashtags))} unique")
    print(f"Brand Tags       : {len(set(all_tagged_users))} unique")
    print(f"Past Ad Partners : {len(set(past_ad_placements))}")


    
    secondary_niche = predict_secondary_niche(all_hashtags, bio, all_tagged_users_in_posts)

    profile_region = posts[0].get('region', "Global")
    location = predict_freeform_location_tiktok(all_captions, bio, profile_region)

    influencer_data = {
        "handle": username,
        "display_name": display_name or "",
        "profile_url": profile_url or "",
        "profile_image_url": avatar_url or "",
        "bio": bio or "",
        "platform": "TikTok",
        "primary_niche": "Health & Wellness",
        "secondary_niche": secondary_niche,
        "locationRegion": location,  # Using locationRegion as per schema
        "followers_count": followers or 0,
        "average_views": avg_views or 0,
        "average_comments": avg_comments or 0,
        "engagement_rate": float(engagement_rate) if engagement_rate else 0.0,
        "hashtags": list(set(all_hashtags)) if all_hashtags else [],
        "email": emails_in_bio[0] if emails_in_bio else None,
        "past_ad_placements": list(set(past_ad_placements)) if past_ad_placements else [],
        "average_likes": likes_data,
        "brand_tags": list(set(all_tagged_users)) if all_tagged_users else [],
        "bio_links": "",  # TikTok doesn't have bio links
        "followers_change": 0,  # Default value
        "followers_change_type": "zero",  # Default value
        "engagement_rate_change": 0,  # Default value
        "engagement_rate_change_type": "zero",  # Default value
        "average_views_change": 0,  # Default value
        "average_views_change_type": "zero",  # Default value
        "average_likes_change": 0,  # Default value
        "average_likes_change_type": "zero",  # Default value
        "average_comments_change": 0,  # Default value
        "average_comments_change_type": "zero",  # Default value
        "buzz_score": 0,  # Default value
        "location": location  # Keep both location and locationRegion for compatibility
    }

    for i in range(min(12, len(recent_posts))):
        post = recent_posts[i]
        influencer_data[f"recent_post_{i+1}"] = {
            "caption": post.get("caption", "") or "",
            "likes": post.get("likes", 0) or 0,
            "comments": post.get("comments", 0) or 0,
            "views": post.get("views", 0) or 0,
            "is_video": bool(post.get("is_video", True)),
            "is_carousel": bool(post.get("is_carousel", False)),
            "video_url": post.get("video_url", ""),
            "hashtags": post.get("hashtags", []) or [],
            "brand_tags": post.get("tagged_users", []) or [],
            "is_paid_partnership": bool(post.get("is_paid_partnership", False)),
            "like_hidden": False,  # TikTok doesn't have hidden likes
            "location": None,  # TikTok doesn't have location tags
            "created_at": post.get("created_at")
        }

    # Check if creator has posted in the last 45 days
    print("\n📅 Checking creator activity...")
    if not is_creator_active(recent_posts, days_threshold=45):
        print(f"🚫 Skipping @{username}: No posts in the last 45 days")
        return {'skipped': True}

    return influencer_data



# ==============================================================================
# --- MAIN EXECUTION LOGIC ---
# ==============================================================================

async def main():
    """Main function to read Excel and trigger platform-specific scrapers."""
    excel_file = "Creators.xlsx"
    if not os.path.exists(excel_file):
        print(f"❌ Error: File '{excel_file}' not found. Please create it with 'Usernames' and 'Platform' columns.")
        return

    try:
        df = pd.read_excel(excel_file)
        if 'Usernames' not in df.columns or 'Platform' not in df.columns:
            print("❌ Error: Excel file must have 'Usernames' and 'Platform' columns.")
            return
    except Exception as e:
        print(f"❌ Error reading Excel file: {e}")
        return

    usernames_to_process = df.dropna(subset=['Usernames', 'Platform']).to_dict('records')
    print(f"🔍 Found {len(usernames_to_process)} creators to process from {excel_file}")
    
    success_count = 0
    failure_count = 0
    skipped_count = 0

    for record in tqdm(usernames_to_process, desc="Processing creators"):
        username = str(record['Usernames']).strip()
        platform = str(record['Platform']).strip().lower()
        
        result = None
        if platform == 'instagram':
            # Instagram processing is synchronous
            result = process_instagram_user(username, platform.capitalize())
            if result and isinstance(result, dict) and result.get('skipped'):
                skipped_count += 1
            elif result:
                success_count += 1
            else:
                failure_count += 1

        elif platform == 'tiktok':
            # TikTok processing is synchronous
            result = process_tiktok_account(username, SCRAPECREATORS_API_KEY, platform.capitalize())
            if result and isinstance(result, dict) and result.get('skipped'):
                skipped_count += 1
            elif result:
                try:
                    response = supabase.table("healthwellness").insert(result).execute()
                    if hasattr(response, 'error') and response.error:
                        print(f"❌ Supabase error for @{username}: {response.error}")
                        failure_count += 1
                    else:
                        print("\n✅ Successfully saved TikTok influencer data to Supabase!")
                        success_count += 1
                        if hasattr(response, 'data') and response.data:
                            creator_id = response.data[0].get('id')
                            if creator_id:
                                print("\n⬇️ Starting media download and upload process...")
                                try:
                                    # Ensure bucket exists
                                    try:
                                        supabase.storage.get_bucket(BUCKET_NAME)
                                    except:
                                        supabase.storage.create_bucket(BUCKET_NAME, {"public": True})
                                    
                                    # Process media for this creator
                                    asyncio.create_task(process_creator_media(creator_id, username, result))
                                    
                                    # Insert sponsored posts into separate table
                                    print("\n📝 Processing sponsored posts...")
                                    recent_posts = [result.get(f"recent_post_{i+1}") for i in range(12) if result.get(f"recent_post_{i+1}")]
                                    insert_sponsored_posts(creator_id, username, recent_posts)
                                    
                                except Exception as media_error:
                                    print(f"⚠️ Media processing error: {str(media_error)}")
                except Exception as e:
                    print(f"❌ Supabase error for @{username}: {e}")
                    failure_count += 1
            else:
                failure_count += 1
            await asyncio.sleep(1) # Rate limit between TikTok API calls

        else:
            print(f"⚠️ Invalid platform '{record['Platform']}' for user {username}. Please use 'Instagram' or 'TikTok'.")
            failure_count += 1

    print("\n✅ Processing complete!")
    print(f"Total processed: {len(usernames_to_process)}")
    print(f"Successful: {success_count}")
    print(f"Skipped (inactive): {skipped_count}")
    print(f"Failed: {failure_count}")

if __name__ == "__main__":
    asyncio.run(main())