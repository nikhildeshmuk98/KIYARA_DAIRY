KIYARA Dairy
A Flask-based dairy e-commerce and operations platform for customers, administrators, and delivery partners.
> **Documentation note:** This README is based on the project route, template, migration, dependency, and configuration audits shared during the KIYARA project review. Verify environment-specific values and any newly added routes against the current source before production changes. Never commit real credentials, customer data, database dumps, or private keys.
---
1. Project at a glance
KIYARA Dairy brings the customer shopping experience and dairy operations into one web application.
The main application is `app.py`. It serves the website, handles authentication and role checks, manages products and carts, creates orders, coordinates payments, exposes customer/admin APIs, and renders dashboards.
Supporting modules include:
`kiyara_ai.py` — KIYARA customer-care/support AI logic.
`ollama_secure_proxy.py` — secure proxy support for the local Ollama integration.
`birthday_scheduler.py` — birthday automation/scheduling support.
The project also contains Jinja templates, static assets, SQL migrations, tests, and deployment configuration.
2. Main technology stack
Area	Technology
Backend	Python, Flask
Database	MySQL
Database driver	PyMySQL
Configuration	`.env` / environment variables
Forms and CSRF	Flask-WTF
Authentication integrations	Authlib / Google OAuth
Payments	Razorpay
Product/media storage	Cloudinary (when configured)
AI	Local Ollama model integration
Analytics	Pandas, NumPy
Charts	Chart.js in the browser
PDF documents	ReportLab
Scheduling	APScheduler
Production server	Gunicorn
Hosting configuration	Render
3. Repository structure
The important project areas are:
```text
KIYARA_DAIRY/
├── app.py
├── kiyara_ai.py
├── ollama_secure_proxy.py
├── birthday_scheduler.py
├── requirements.txt
├── Procfile
├── render.yaml
├── .env.example
├── .env                         # local secrets; do not commit
├── README.md
├── migrations/
│   ├── 001_birthday_tables.sql
│   ├── 002_birthday_delivery_person.sql
│   ├── 003_delivery_partner_role.sql
│   ├── 004_birthday_partner_delivery.sql
│   ├── 005_birthday_greeting_tracking.sql
│   └── 20261223_special_offers.sql
├── templates/
│   ├── base.html
│   ├── user/
│   ├── admin/
│   └── delivery_partner/
├── static/
│   ├── css/
│   ├── images/
│   ├── js/
│   ├── uploads/
│   └── vedios/
├── tests/
│   ├── test_auth.py
│   ├── test_orders.py
│   ├── test_products.py
│   ├── test_reviews.py
│   └── tests/
│       └── test_kiyara_ai_smoke.py
└── database_backups/             # keep private; never publish
```
Some local backup/patch scripts may also exist. They are not necessarily runtime modules. Do not execute patch or migration scripts merely because they appear in the repository; inspect their purpose first.
4. User roles
Customer
A customer can register or sign in, browse products, manage a cart and wishlist, place orders, pay, track orders, manage profile/addresses, use subscriptions, submit reviews, and use customer support features.
Administrator
An administrator manages products, categories, customers, orders, offers, coupons, delivery partners, reviews, subscriptions, birthday gifts, notifications, and business analytics.
Delivery partner
A delivery partner uses the delivery dashboard and authorized claim/update flows to handle assigned deliveries. Access is role-restricted.
The application uses authentication and role checks on protected routes. A logged-in session alone should not be treated as permission to access every role's pages.
5. Customer journey — end to end
A visitor opens the home page and browses the product catalogue.
The visitor registers or logs in. Google sign-in is available when OAuth is configured.
The customer views product details and may submit product reviews.
The customer adds products or eligible offers to the cart.
The customer reviews the cart, address, delivery details, and checkout total.
The application creates an order and presents the selected payment flow.
For Razorpay payments, the customer opens the payment page and completes payment through Razorpay.
The server verifies the payment response/signature and checks the related order/payment details before marking an order paid.
The customer can view order history and order details, and receive supported notifications/emails.
The customer can manage subscriptions, wishlist, profile, addresses, website-experience review, and analytics.
Important: a successful browser redirect alone is not proof of payment. The server-side verification/capture result is authoritative.
6. Administrator journey
An administrator signs in with an authorized admin account.
The admin dashboard provides entry points to operations.
Product and category tools maintain the catalogue.
Offers and coupon tools manage promotions.
Order tools allow staff to inspect orders and update permitted statuses.
Delivery-partner tools manage partner accounts/status and delivery assignment workflows.
Subscription tools support review, approval/rejection, and delivery updates.
Review and notification tools support customer engagement.
Analytics pages show operational/business metrics and can produce a PDF report.
Use the application's intended admin workflows. Avoid direct SQL updates unless a reviewed maintenance task specifically requires them.
7. Delivery partner journey
The delivery-partner area is separate from customer and admin areas. Partners access their dashboard after authentication and role validation. The audited routes include claim updates and OTP-based handover steps. Admin assignment and partner claim/handover actions should be tested with dedicated test accounts before production use.
8. Main feature areas
Catalogue and product reviews
Product listing and product detail pages.
Product review submission.
Review likes and review deletion endpoints.
Admin product create/edit/enable-disable/delete operations.
Category management.
Cart, checkout, and orders
Cart display, add, update, and remove.
Offer-to-cart support.
Pincode lookup endpoint.
Checkout and order creation.
Customer order list and detail pages.
Order cancellation request flow.
Admin order details, status changes, invoice PDF, and COD OTP endpoints.
Payments
Razorpay payment page and server-side verification endpoints.
Payment records are associated with orders.
Payment verification must validate the expected Razorpay order/payment details and signature before the application treats payment as successful.
Inventory deduction is tied to the successful payment/order workflow as implemented by the application.
Payment status and bank settlement are different concepts. An order may show paid after a successful gateway payment while the payment provider's bank settlement is still pending. Check the Razorpay dashboard's settlement status and UTR for actual payout confirmation.
Offers and coupons
Customer-facing offers page.
Admin offer creation, editing, toggling, archiving, and restoring.
Coupon creation, editing, toggling, and deletion.
Offer/cart/order snapshot tables preserve the applied promotion details for relevant orders.
Promotional IDs, prices, and active offers are database content and can change. Do not treat sample offer values from a test environment as permanent business rules.
Subscriptions
Customer subscription creation and cancellation.
Subscription payment flow.
Admin subscription review and approve/reject actions.
Subscription delivery updates and COD collection endpoint.
Subscription plans, items, payments, and delivery records.
Wishlist and customer profile
Wishlist page and product toggle.
Profile and settings pages.
Customer address management is represented in the application data model and checkout flow.
Website experience reviews
Customers can submit a website-experience rating/review through the dedicated customer page. The audited implementation supports a 1–5 star rating, text validation, and positive/neutral/negative sentiment classification. Admins can review submissions from the admin website-reviews page. The feature is not limited to customers who have completed an order.
Birthday gift workflow
Birthday gift pages and admin tools support the gift claim process. The audited project includes birthday settings/claims/events, OTP and delivery tracking tables, and partner-related delivery steps. The scheduler module supports birthday automation. Confirm the current environment's automation settings before enabling scheduled production actions.
Notifications and email
The application includes customer notifications, mark-read/read-all operations, and admin notification management. Email-related flows in the project include account-related messages and supported order, support, OTP, and birthday workflows. Actual delivery depends on valid SMTP/bridge configuration and provider availability. A route returning success does not by itself prove that an email reached the recipient's inbox; check application logs and the mail provider.
Customer location display
The customer dashboard includes an area/locality display supported by a customer location API. The audited endpoint accepts a location request and uses reverse geocoding (Nominatim/OpenStreetMap) with caching. It is intended to display a useful locality label, not to continuously track the customer. Respect browser location permission and OpenStreetMap attribution requirements.
Customer analytics
Customer page: `/user-analytics`
Customer API: `/api/customer/analytics`
The audited implementation uses Pandas and NumPy for calculations, Chart.js for charts, and a periodic refresh.
It includes order/spending trends, summary KPIs, order/payment/product/category/subscription visualizations, and recent orders.
Analytics are derived from the records available to the signed-in customer. Empty or zero values can be valid when the account has no matching activity.
Admin analytics
Admin analytics page and live/advanced API endpoints.
PDF report endpoint.
Admin-only access should be preserved.
KIYARA AI customer care
The AI feature is designed around a local Ollama service rather than requiring a paid OpenAI API. The customer chat API and history API provide the chat experience. The AI module can use product/catalogue context, page context, and conversation history to produce relevant responses. The model/service must be running and reachable for AI responses to work.
The configured local Ollama address is commonly `http://127.0.0.1:11434`, with a model such as `llama3:latest`; confirm the actual `.env` and installed model list on each machine. Do not expose the Ollama service publicly without appropriate access controls.
Support questions involving order status, payment, refunds, or cancellation may require human review. The AI must not claim that a refund, cancellation, payment, or order update has happened unless the application confirms it.
9. Important audited routes
The following routes were present in the route audit shared for this README. This is a reference list, not a replacement for checking the current `app.py`.
Public, authentication, and customer routes
Route	Purpose
`/`	Home page
`/products`	Product catalogue
`/product/<slug>`	Product details
`/product/<slug>/review`	Submit product review
`/review/<review_id>/like`	Like a review
`/review/<review_id>/delete`	Delete a review
`/register`	Registration
`/login`	Login
`/logout`	Logout
`/forgot-password`	Password reset request
`/reset-password/<token>`	Reset password
`/account/connect-google`	Start Google account connection
`/login/google`	Google login
`/login/google/callback`	Google OAuth callback
`/api/customer/location`	Customer location/locality API
`/user-dashboard`	Customer dashboard
`/cart`	Cart page
`/cart/add/<product_id>`	Add cart item
`/cart/update/<item_id>`	Update cart item
`/cart/remove/<item_id>`	Remove cart item
`/offers/<offer_id>/add-to-cart`	Add offer to cart
`/api/pincode/<pin>`	Pincode lookup
`/checkout`	Checkout/order creation
`/razorpay/payment/<order_id>`	Payment page
`/razorpay/verify/<order_id>`	Verify payment
`/orders/<order_id>/cancel`	Customer cancellation request
`/my-orders`	Customer order history
`/my-orders/<order_id>`	Customer order details
`/api/notifications/latest`	Latest notifications API
`/notifications`	Customer notifications
`/notifications/<notification_id>/read`	Mark notification read
`/notifications/read-all`	Mark all notifications read
`/offers`	Customer offers
`/subscriptions`	Customer subscriptions
`/subscriptions/<subscription_id>/cancel`	Cancel subscription
`/subscriptions/<subscription_id>/payment`	Subscription payment page
`/subscriptions/<subscription_id>/payment/verify`	Verify subscription payment
`/wishlist`	Wishlist
`/wishlist/toggle/<product_id>`	Add/remove wishlist product
`/profile`	Customer profile
`/my-website-review`	Website-experience review
`/website-review/dismiss`	Dismiss review prompt
`/my-website-review/delete`	Delete own website review
`/settings`	Customer settings
`/contact`	Contact/support form
`/birthday-gift`	Customer birthday gift page
`/birthday-gift/accept`	Accept gift
`/birthday-gift/verify`	Verify gift OTP
`/user-analytics`	Customer analytics page
`/api/customer/analytics`	Customer analytics data API
`/api/kiyara/history`	KIYARA chat history
`/api/kiyara/chat`	KIYARA chat endpoint
Admin routes
Route	Purpose
`/admin`	Admin dashboard
`/admin/notifications`	Admin notifications
`/admin/delivery-partners`	Manage delivery partners
`/admin/delivery-partners/<partner_id>/status`	Update partner status
`/admin/website-reviews`	Review website feedback
`/admin/analytics`	Admin analytics page
`/api/admin/analytics/live`	Live admin analytics API
`/api/admin/analytics/advanced`	Advanced analytics API
`/admin/analytics/pdf`	Analytics PDF
`/admin/order-cancellations/<request_id>/review`	Review cancellation request
`/admin/orders`	Admin order list
`/admin/orders/<order_id>`	Admin order details
`/admin/orders/<order_id>/invoice`	Order invoice PDF
`/admin/orders/<order_id>/status`	Update order status
`/admin/orders/<order_id>/request-cod-otp`	Request COD OTP
`/admin/orders/<order_id>/verify-cod-otp`	Verify COD OTP
`/admin/offers`	Manage offers
`/admin/offers/<offer_id>/edit`	Edit offer
`/admin/offers/<offer_id>/archive`	Archive offer
`/admin/offers/<offer_id>/restore`	Restore offer
`/admin/offers/<offer_id>/toggle`	Toggle offer
`/admin/coupons`	Manage coupons
`/admin/coupons/<coupon_id>/toggle`	Toggle coupon
`/admin/coupons/<coupon_id>/edit`	Edit coupon
`/admin/coupons/<coupon_id>/delete`	Delete coupon
`/admin/products`	Manage products
`/admin/products/add`	Add product page
`/admin/products/<product_id>/edit`	Edit product
`/admin/products/<product_id>/toggle`	Toggle product
`/admin/products/<product_id>/delete`	Delete product
`/admin/subscriptions`	Manage subscriptions
`/admin/subscriptions/<subscription_id>`	Subscription details
`/admin/subscriptions/<subscription_id>/approve`	Approve subscription
`/admin/subscriptions/<subscription_id>/reject`	Reject subscription
`/admin/subscription-deliveries/<delivery_id>/update`	Update subscription delivery
`/admin/subscription-deliveries/<delivery_id>/collect-cod`	Record subscription COD collection
`/admin/birthday-gifts`	Manage birthday gifts
`/admin/birthday-gifts/claim/update`	Update birthday claim
`/admin/birthday-gifts/claim/assign`	Assign birthday delivery
Delivery partner and health routes
Route	Purpose
`/delivery-partner`	Delivery partner dashboard
`/delivery-partner/claim/update`	Update delivery claim
`/delivery-partner/claim/request-handover-otp`	Request handover OTP
`/delivery-partner/claim/verify-handover-otp`	Verify handover OTP
`/health`	Health check
10. Database overview
The application uses MySQL. The audited table names include:
Identity and customer data: `users`, `addresses`
Catalogue: `products`, `categories`, `product_ingredients`
Cart and wishlist: `carts`, `cart_items`, `wishlists`, `wishlist_items`
Orders and payments: `orders`, `order_items`, `payments`, `inventory_movements`
Reviews: `reviews`, `review_likes`, `website_experience_reviews`
Promotions: `offers`, `offer_items`, `coupons`, `cart_combo_applications`, `cart_combo_application_items`, `order_combo_discounts`, `order_combo_discount_items`, `order_special_discounts`, `order_special_discount_items`
Subscriptions: `subscription_plans`, `subscription_items`, `subscription_payments`, `subscription_deliveries`, `subscription_delivery_items`, `subscription_changes`
Notifications and support: `notifications`, `contact_messages`
AI conversation data: `kiyara_ai_conversations`, `kiyara_ai_memories`, `kiyara_ai_messages`
Birthday gifts: `birthday_gift_settings`, `birthday_gift_claims`, `birthday_gift_events`, `birthday_delivery_otps`, `birthday_greeting_deliveries`
Welcome email tracking: `customer_welcome_emails`
Order cancellation: `order_cancellation_requests`
The exact schema, indexes, foreign keys, and migration state must be checked against the active database. Table names above are from the shared audit and should not be used as instructions to create or alter tables.
Database safety rules
Take a verified database backup before any schema/data change.
Prefer read-only `SELECT`, `SHOW`, and schema inspection first.
Review migration SQL before running it.
Never run destructive SQL just to make a screen appear correct.
Do not put database dumps or customer records in Git.
Confirm the target database host/name before any write operation.
11. Environment configuration
Create a local `.env` file from `.env.example` and enter secrets locally. The following variable names were found in the configuration audit; some integrations are optional and depend on enabled features.
Flask and database
```dotenv
SECRET_KEY=
FLASK_DEBUG=
FLASK_HOST=
SESSION_COOKIE_SECURE=

DB_HOST=
DB_PORT=3306
DB_NAME=
DB_USER=
DB_PASSWORD=
DB_SSL_CA=
```
Email
```dotenv
MAIL_SERVER=
MAIL_PORT=
MAIL_USE_SSL=
MAIL_USERNAME=
MAIL_PASSWORD=
MAIL_DEFAULT_SENDER=
SUPPORT_EMAIL=
```
Google OAuth
```dotenv
GOOGLE_CLIENT_ID=
GOOGLE_CLIENT_SECRET=
```
Cloudinary
```dotenv
CLOUDINARY_CLOUD_NAME=
CLOUDINARY_API_KEY=
CLOUDINARY_API_SECRET=
```
Razorpay
```dotenv
RAZORPAY_KEY_ID=
RAZORPAY_KEY_SECRET=
```
Use the correct Live or Test credentials for the intended environment. Keep the key ID and secret paired from the same Razorpay mode. Never paste secrets into chat, source control, screenshots, or public logs.
KIYARA AI and optional email bridge
```dotenv
KIYARA_OLLAMA_URL=http://127.0.0.1:11434
KIYARA_EMAIL_WEB_APP_URL=
KIYARA_API_TOKEN=
```
The email bridge variables are optional integration settings where that bridge is enabled. Keep its token private.
Birthday automation
```dotenv
BIRTHDAY_AUTOMATION_ENABLED=
```
Only enable production automation after checking scheduler behavior, timezone, duplicate-send protection, and mail configuration.
`.env` rules
`.env` must remain private and must not be committed.
`.env.example` should contain variable names and safe placeholders only.
Configure Render environment variables separately from the local `.env`.
Do not print secret values when auditing configuration. Print only `SET` / `MISSING`.
12. Local setup
The following steps assume Windows PowerShell and the project folder:
```powershell
cd "C:\Users\divya\Desktop\KIYARA_DAIRY"
```
Create and activate a virtual environment if one is not already in use:
```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\Activate.ps1
```
Install dependencies:
```powershell
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```
Configure `.env` using `.env.example`, then make sure the MySQL server and intended database are available.
Start the app:
```powershell
python app.py
```
Open:
```text
http://127.0.0.1:5000
```
Do not run a second copy of the app against the same database unless that is intentional.
13. Running tests and safe checks
Run the test suite:
```powershell
cd "C:\Users\divya\Desktop\KIYARA_DAIRY"
python -m pytest -q
```
Compile the main Python modules:
```powershell
python -m py_compile app.py kiyara_ai.py ollama_secure_proxy.py birthday_scheduler.py
```
Check Git changes without modifying anything:
```powershell
git status --short
git diff --check
```
A successful compile confirms Python syntax only. It does not prove database connectivity, payment verification, email delivery, or every browser workflow.
For changes to an existing feature:
Identify the exact route, template, helper, and database dependency.
Back up the file before editing.
Preserve existing working behavior.
Make the smallest change possible.
Run compile and focused tests.
Verify the intended browser workflow using a test account.
Confirm database/payment/email side effects before production use.
14. Deployment
The audited `Procfile` uses Gunicorn:
```text
web: gunicorn --workers 1 --threads 4 --timeout 180 app:app
```
The audited `render.yaml` configures a Python web service, installs `requirements.txt`, uses the Gunicorn command, checks `/` for health, and has automatic deployment disabled.
Typical deployment checklist:
Confirm local tests and syntax checks pass.
Review `git status` and `git diff`.
Ensure `.env`, database backups, logs, and private uploads are not staged.
Commit only the intended files.
Push the intended branch.
Review Render environment variables without exposing their values.
Deploy deliberately (auto-deploy is configured off in the audited file).
Check Render logs and `/health`.
Test critical flows with approved test accounts.
Verify payment, email, and settlement states in their provider dashboards.
Production environment variables must be configured in Render's service settings. A local `.env` file is not automatically uploaded to Render.
15. Security and operational checklist
Use a strong, private Flask `SECRET_KEY`.
Keep database, SMTP, OAuth, Cloudinary, Razorpay, and bridge secrets out of Git.
Use HTTPS in production and secure cookie settings appropriate to the deployment.
Preserve CSRF protection for state-changing browser requests.
Keep role checks on customer, admin, and delivery-partner routes.
Validate all user input on the server.
Do not trust payment success values supplied only by the browser.
Avoid logging passwords, tokens, full payment secrets, or unnecessary personal data.
Restrict upload types and sizes; review uploaded content handling.
Keep backups private and test restoration procedures.
Review scheduler jobs to prevent duplicate emails or duplicate gifts.
Use test accounts and test payment mode for development.
Do not run migrations or destructive SQL without backup and explicit review.
16. Troubleshooting guide
App does not start
Activate the correct virtual environment.
Install dependencies from `requirements.txt`.
Check Python version and import errors.
Check required environment variable presence without printing secret values.
Confirm MySQL is running and the configured database is reachable.
Database connection error
Verify `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, and whether the database server is running.
Check network/firewall/SSL requirements for hosted databases.
Do not change production database settings based on a local error without confirming the target.
Razorpay payment issue
Confirm the app and Razorpay dashboard are using the same mode (Test or Live).
Confirm the key ID and secret belong to that same mode.
Check server logs for order creation and verification errors.
Confirm the Razorpay order ID and amount match the application order.
Do not mark an order paid manually just because the customer sees a success page.
For bank payout, inspect Razorpay Settlements and the bank statement; a captured payment is not the same as a completed settlement.
Email not received
Check SMTP/bridge variable presence and provider configuration.
Check application logs for send errors.
Check spam/promotions folders and recipient address.
Check the mail provider's sent/delivery logs.
Do not claim an email was delivered based only on a successful page response.
KIYARA AI unavailable
Confirm Ollama is installed and running.
Confirm the configured Ollama URL is reachable from the Flask process.
Confirm the expected model is installed.
Review the proxy and application logs without exposing tokens.
Charts or analytics appear empty
Confirm the signed-in account has relevant records.
Inspect the analytics API response and browser console.
Empty datasets or zero totals may be legitimate for a new account.
Confirm chart JavaScript assets load correctly.
17. Project migrations
The audited migration files are:
`001_birthday_tables.sql`
`002_birthday_delivery_person.sql`
`003_delivery_partner_role.sql`
`004_birthday_partner_delivery.sql`
`005_birthday_greeting_tracking.sql`
`20261223_special_offers.sql`
These files document schema evolution. Before applying any migration, compare it with the active schema and migration history, take a database backup, and understand whether it is safe to run more than once. Do not blindly execute all migration files on a production database.
18. Useful project commands
```powershell
# Go to project
cd "C:\Users\divya\Desktop\KIYARA_DAIRY"

# Start local app
python app.py

# Compile Python files
python -m py_compile app.py kiyara_ai.py ollama_secure_proxy.py birthday_scheduler.py

# Run tests
python -m pytest -q

# Inspect changed files
git status --short

# Inspect unstaged changes
git diff

# Inspect staged file names
git diff --cached --name-only

# Check whitespace/conflict markers
git diff --check
```
Avoid `git add .` when the repository contains unrelated untracked files. Stage only the exact files intended for a commit.
19. Current project workflow principles
The safest way to maintain KIYARA is to protect the working baseline:
Read before write.
Back up before edit.
Verify before deploy.
Keep database changes separate from code-only changes.
Keep payment and email testing explicit.
Preserve existing customer accounts and test accounts.
Do not commit secrets, local environment files, database dumps, or generated private customer documents.
Record whether files, database, customer accounts, payments, emails, GitHub, and Render were changed.
20. Final architecture summary
```text
Customer / Admin / Delivery Partner browser
                  |
                  v
          Flask application
                app.py
                  |
       +----------+-----------+
       |          |           |
       v          v           v
     MySQL     Templates    Static assets
   data store   (Jinja)    CSS / JS / media
       |
       +---- Orders / Payments / Inventory
       |
       +---- Offers / Coupons / Subscriptions
       |
       +---- Reviews / Notifications / Support
       |
       +---- Birthday gift and delivery tracking

Flask application
       |
       +---- Razorpay payment services
       +---- SMTP / optional email bridge
       +---- Google OAuth (if configured)
       +---- Cloudinary (if configured)
       +---- Ollama local AI service
       +---- Analytics calculations and PDF reports
```
KIYARA's main request lifecycle: a user interacts with the Flask UI; Flask authenticates and authorizes the request; application logic validates the input; MySQL stores or retrieves the relevant records; external services are called only where configured; and the response is rendered as a page, API response, notification, or document.