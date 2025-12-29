import os
import requests
import mimetypes
import time

# --- CONFIGURATION ---
SHOP_URL = "tnsa37-21.myshopify.com" 
# PASTE YOUR NEW TOKEN BELOW (Keep the quote marks!)
ACCESS_TOKEN = "(your shopify token here)" 

# NOTE: The 'r' before the string handles Windows backslashes correctly
IMAGE_DIRECTORY = r"(file directory here)" 
LOG_FILE = "unmatched_images.log"

# Updated to a newer stable version
API_VERSION = "2024-10" 
GRAPHQL_ENDPOINT = f"https://{SHOP_URL}/admin/api/{API_VERSION}/graphql.json"

HEADERS = {
    "X-Shopify-Access-Token": ACCESS_TOKEN,
    "Content-Type": "application/json"
}

def shopify_graphql(query, variables=None):
    """Helper to send GraphQL requests"""
    while True:
        try:
            response = requests.post(GRAPHQL_ENDPOINT, json={"query": query, "variables": variables}, headers=HEADERS)
            
            # Simple Rate Limit Handling
            if response.status_code == 429:
                print("Rate limit hit, waiting 2 seconds...")
                time.sleep(2)
                continue
            
            # Handle non-200 HTTP errors
            response.raise_for_status()
            
            result = response.json()
            if 'errors' in result:
                print(f"API Error: {result['errors']}")
                return None
            return result
            
        except requests.exceptions.RequestException as e:
            print(f"Network error: {e}")
            return None

def get_product_map():
    """Fetches all products and creates a map of SKU -> Product ID."""
    print("Fetching all products from Shopify...")
    product_map = {}
    has_next_page = True
    cursor = None

    query = """
    query ($cursor: String) {
      products(first: 200, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        edges {
          node {
            id
            variants(first: 10) {
              edges {
                node { sku }
              }
            }
          }
        }
      }
    }
    """

    while has_next_page:
        result = shopify_graphql(query, {"cursor": cursor})
        if not result: break
        
        data = result['data']['products']
        for edge in data['edges']:
            product = edge['node']
            p_id = product['id']
            
            for variant_edge in product['variants']['edges']:
                sku = variant_edge['node']['sku']
                if sku:
                    product_map[sku.strip()] = p_id

        has_next_page = data['pageInfo']['hasNextPage']
        cursor = data['pageInfo']['endCursor']
        print(f"Mapped {len(product_map)} SKUs so far...")

    return product_map

def staged_upload_create(filename, mime_type):
    """Step 1: Request a target URL from Shopify"""
    query = """
    mutation stagedUploadsCreate($input: [StagedUploadInput!]!) {
      stagedUploadsCreate(input: $input) {
        stagedTargets {
          url
          resourceUrl
          parameters { name value }
        }
      }
    }
    """
    variables = {
        "input": [{
            "filename": filename,
            "mimeType": mime_type,
            "httpMethod": "POST",
            "resource": "PRODUCT_IMAGE"
        }]
    }
    
    result = shopify_graphql(query, variables)
    if result and 'data' in result:
        return result['data']['stagedUploadsCreate']['stagedTargets'][0]
    return None

def upload_file_to_target(staged_target, file_path):
    """Step 2: Upload to the Google Cloud URL"""
    url = staged_target['url']
    parameters = staged_target['parameters']
    data = {p['name']: p['value'] for p in parameters}
    
    with open(file_path, 'rb') as f:
        files = {'file': f}
        response = requests.post(url, data=data, files=files)
        response.raise_for_status()

def attach_media_to_product(product_id, resource_url):
    """Step 3: Attach the uploaded file to the product"""
    query = """
    mutation productCreateMedia($media: [CreateMediaInput!]!, $productId: ID!) {
      productCreateMedia(media: $media, productId: $productId) {
        media { id status }
        mediaUserErrors { field message }
      }
    }
    """
    variables = {
        "productId": product_id,
        "media": [{
            "originalSource": resource_url,
            "mediaContentType": "IMAGE"
        }]
    }
    
    result = shopify_graphql(query, variables)
    if result and 'data' in result:
        user_errors = result['data']['productCreateMedia']['mediaUserErrors']
        if user_errors:
            print(f"⚠️ Error linking image: {user_errors}")

def log_unmatched(filename, message=""):
    """Writes unmatched filenames to a log file"""
    with open(LOG_FILE, "a") as f:
        f.write(f"{filename} {message}\n")

def main():
    # 1. Build Map
    sku_map = get_product_map()
    
    if not sku_map:
        print("No products found or API error. Exiting.")
        return

    # Sort SKUs by length (descending)
    sorted_skus = sorted(sku_map.keys(), key=len, reverse=True)
    
    print(f"Found {len(sorted_skus)} unique SKUs. Checking folder: {IMAGE_DIRECTORY}")

    # 2. Iterate Files
    if not os.path.exists(IMAGE_DIRECTORY):
        print(f"❌ Error: Directory not found: {IMAGE_DIRECTORY}")
        return

    files = [f for f in os.listdir(IMAGE_DIRECTORY) if f.lower().endswith(('.png', '.jpg', '.jpeg', '.webp'))]
    print(f"Found {len(files)} images in folder.")
    
    for filename in files:
        matched_sku = None
        
        # FIND THE MATCH
        for sku in sorted_skus:
            if filename.startswith(sku):
                matched_sku = sku
                break
        
        if matched_sku:
            product_id = sku_map[matched_sku]
            file_path = os.path.join(IMAGE_DIRECTORY, filename)
            mime_type = mimetypes.guess_type(file_path)[0] or 'image/jpeg'
            
            print(f"✅ Match: {filename} -> SKU: {matched_sku}")
            
            try:
                target = staged_upload_create(filename, mime_type)
                if target:
                    upload_file_to_target(target, file_path)
                    attach_media_to_product(product_id, target['resourceUrl'])
                else:
                    print("Failed to get upload target.")
            except Exception as e:
                print(f"❌ Failed to upload {filename}: {e}")
                log_unmatched(filename, f"- ERROR: {str(e)}")
        else:
            print(f"⚠️ No Match: {filename}")
            log_unmatched(filename, "- No matching SKU found")

if __name__ == "__main__":
    # Clear previous log
    if os.path.exists(LOG_FILE): os.remove(LOG_FILE)
    main()