# KIYARA Dairy
### A Full-Stack Dairy E-Commerce, Business Operations & Customer Engagement Platform

**KIYARA Dairy** is a Flask-based dairy e-commerce and business management platform designed to bring customers, administrators, and delivery partners together through a unified digital system.

The platform combines online product shopping, order processing, digital payments, inventory-related workflows, subscription management, delivery operations, customer engagement, analytics, and AI-powered customer support.

It is designed around practical business requirements: reliable order processing, secure payment verification, role-based access, customer experience, operational visibility, and maintainable application architecture.

---

## 1. Project Overview

Traditional dairy businesses often manage customer orders, recurring subscriptions, deliveries, payments, customer communication, and promotional activities across separate systems.

KIYARA Dairy addresses these operational challenges through a centralized web application.

The platform provides:

- A customer-facing online dairy store.
- An administrator dashboard for business operations.
- A dedicated delivery partner interface.
- Secure online payment integration.
- Order and delivery management workflows.
- Recurring dairy subscription functionality.
- Automated customer engagement features.
- Festival and birthday experiences.
- Customer and business analytics.
- AI-powered customer support.

**Project objective:** Build a practical, scalable, and user-friendly digital platform that supports both e-commerce and day-to-day dairy business operations.

## 2. Key Highlights

| Area | Implementation |
|---|---|
| Backend | Python, Flask |
| Database | MySQL-compatible TiDB Cloud |
| Database access | PyMySQL |
| Frontend | HTML, CSS, JavaScript, Jinja2 |
| Payments | Razorpay |
| Media storage | Cloudinary |
| Authentication | Flask authentication, role checks, optional Google OAuth |
| AI support | Local Ollama integration |
| Analytics | Pandas, NumPy, Chart.js |
| PDF generation | ReportLab |
| Scheduling | APScheduler |
| Production hosting | Render |
| Application server | Gunicorn |
| Security | CSRF protection, server-side validation, environment-based secrets |

## 3. User Roles and Access Control

The application supports three primary user roles.

### Customer

Customers can:

- Register, sign in, and manage their accounts.
- Browse dairy products and categories.
- View product information.
- Add products to their shopping cart.
- Manage their wishlist.
- Place orders and complete checkout.
- Pay using Razorpay where enabled.
- Track order status.
- View previous orders.
- Request order cancellation.
- Manage profile information and addresses.
- Create and manage subscriptions.
- Submit product reviews.
- Submit website experience reviews.
- View notifications.
- Access customer analytics.
- Use KIYARA AI customer support.
- Participate in eligible birthday and promotional experiences.

### Administrator

Administrators can manage business operations through protected admin routes.

Capabilities include:

- View business dashboard.
- Manage products and categories.
- Manage customer accounts.
- View and process orders.
- Manage order cancellations.
- Manage payment-related workflows.
- Manage delivery partners.
- Manage offers and coupons.
- Manage subscriptions.
- Review customer feedback.
- Manage notifications.
- Manage birthday gift operations.
- Manage festival campaigns and media.
- View business analytics.
- Generate PDF reports.

### Delivery Partner

Delivery partners have a separate role-restricted dashboard.

They can:

- Access assigned delivery workflows.
- View relevant delivery information.
- Perform authorized delivery claim updates.
- Complete supported handover verification steps.
- Use OTP-based delivery confirmation workflows.

Access is controlled through authentication and role validation rather than simply checking whether a user is logged in.

## 4. Major Features and Functional Modules

### 4.1 Online Dairy Store

The customer shopping experience includes:

- Product catalogue.
- Product category browsing.
- Product detail pages.
- Product reviews and ratings.
- Shopping cart management.
- Wishlist functionality.
- Offers and promotional products.
- Checkout and order creation.

The application is designed to provide a straightforward shopping experience across desktop and mobile devices.

### 4.2 Shopping Cart and Order Management

The cart and order workflows support:

- Adding products to the cart.
- Updating quantities.
- Removing cart items.
- Adding eligible promotional offers.
- Calculating checkout totals.
- Managing order creation.
- Viewing customer order history.
- Viewing individual order details.
- Submitting cancellation requests.
- Administrative order processing.

Order-related information is handled through the application's database workflows.

Payment verification and order status changes are treated as server-side operations.

### 4.3 Razorpay Payment Integration

Razorpay is integrated for online payment processing.

The payment workflow includes:

1. Customer selects the online payment option.
2. Application creates or initiates the relevant payment workflow.
3. Customer completes the payment through Razorpay.
4. Server verifies the payment response and signature.
5. Application validates the associated order and payment information.
6. Payment status is updated through the relevant application workflow.

Important payment safeguards:

- A browser redirect alone is not considered proof of payment.
- Payment signatures must be verified server-side.
- Payment and order references must be validated.
- Payment status and bank settlement status are treated as separate concepts.

### 4.4 Razorpay Automatic Refund Management

The project includes an automatic refund handling workflow for eligible order cancellations.

Key components include:

- Razorpay refund integration.
- Refund-related database records.
- Refund webhook endpoint.
- Refund event handling.
- Refund status tracking.
- Handling of refund success and failure events.
- Administrative cancellation integration.

The webhook endpoint is configured for refund-related events such as:

- `refund.created`
- `refund.processed`
- `refund.failed`
- `refund.speed_changed`

The application uses provider events to support refund status synchronization.

Refund processing must remain tied to the verified payment and cancellation workflow. Testing should use approved test transactions rather than real customer payments.

### 4.5 Delivery Confirmation OTP

The project includes a separate OTP confirmation workflow for eligible Razorpay-paid deliveries.

The intended eligibility checks include:

- Razorpay payment method.
- Paid payment status.
- Delivered order status.
- Captured payment information.
- Valid payment provider reference.

Security controls include:

- Six-digit OTP.
- HMAC-based verification.
- Five-minute expiry.
- Resend cooldown.
- Limited verification attempts.
- Email notification after the relevant database transaction commits.

This workflow is separate from COD and birthday gift handover OTP functionality.

### 4.6 Dairy Subscription Management

Recurring dairy requirements are supported through a subscription module.

Customer capabilities:

- View available subscription plans.
- Create subscriptions.
- Manage eligible subscriptions.
- Cancel subscriptions.
- Access subscription payment workflows.

Administrator capabilities:

- Review subscription requests.
- Approve or reject subscriptions.
- View subscription information.
- Update subscription delivery records.
- Manage supported COD collection workflows.

The subscription module is intended to support recurring customer relationships rather than only one-time purchases.

### 4.7 Inventory and Order Operations

The application connects order and payment workflows with relevant inventory operations.

The business workflow includes:

- Product and catalogue management.
- Order item records.
- Payment status handling.
- Inventory movement records.
- Administrative order status updates.

Inventory-related operations should be verified against the application's actual transaction logic before production maintenance or manual database updates.

### 4.8 KIYARA Festival Experience Management

One of the platform's distinctive customer engagement features is its festival experience management system.

Administrators can manage festival campaigns through the festival administration interface.

Supported festival themes include:

- New Year.
- Sankranti.
- Ugadi.
- Holi.
- Ramzan / Eid.
- Diwali.
- Dussehra.
- Christmas.

The festival media workflow supports:

- Festival GIF upload.
- Festival banner upload.
- Festival message management.
- Festival logo upload.
- Draft campaign management.
- Campaign activation and deactivation.
- Customer-facing festival theme rendering.

#### Customer-facing experience

The homepage festival experience supports an automatic single-slide media presentation.

Depending on available campaign media, the experience can display:

- GIF.
- Festival banner.
- Festival message.
- A combination of available media.

The slideshow is designed to use smooth transitions, responsive presentation, and image containment to preserve the uploaded media's appearance.

The festival logo can replace the normal header logo while an eligible festival campaign is active.

When the festival campaign ends or is deactivated, the original KIYARA logo is used again.

**Important priority rule:** Birthday mode takes priority over festival styling.

Festival media is stored using Cloudinary when configured, while campaign metadata and media URLs are stored in the database.

### 4.9 Birthday Gift and Automation System

The project includes a birthday-based customer engagement and gift workflow.

The birthday module supports:

- Birthday eligibility checks.
- Customer birthday experience.
- Birthday gift settings.
- Gift claim workflows.
- OTP verification.
- Delivery tracking.
- Delivery partner integration.
- Birthday greeting delivery tracking.

The scheduler module supports birthday automation.

Production automation must be enabled only after verifying timezone handling, duplicate-send protection, scheduler behavior, and email configuration.

### 4.10 Notifications and Email

The application includes customer and administrator notification functionality.

Supported capabilities include:

- Customer notifications.
- Latest notification API.
- Mark individual notifications as read.
- Mark all notifications as read.
- Administrative notification management.
- Supported order and account-related email workflows.
- OTP-related email workflows.
- Birthday and promotional communication where configured.

Email delivery depends on the configured SMTP or supported email bridge and the external provider.

A successful application response alone does not prove that an email reached the recipient's inbox.

### 4.11 KIYARA AI Customer Support

KIYARA AI is designed to provide contextual customer support using a local Ollama integration.

The AI module supports:

- Customer chat interface.
- Chat API.
- Conversation history.
- Product and catalogue context.
- Page context.
- Conversation-aware responses.
- Customer support assistance.

The implementation is designed around a locally hosted Ollama model, such as `llama3:latest`, instead of requiring a paid hosted LLM API.

The AI service must be running and reachable from the Flask application environment for responses to work.

Sensitive operations such as payments, refunds, cancellations, and order changes must be confirmed by the application rather than assumed from an AI-generated response.

### 4.12 Product Reviews and Website Feedback

The project supports two types of customer feedback.

**Product reviews**

- Product-specific reviews.
- Review submission.
- Review likes.
- Authorized review deletion.

**Website experience reviews**

- Dedicated customer review page.
- Rating from 1 to 5 stars.
- Review text validation.
- Positive, neutral, and negative sentiment classification.
- Administrative review management.

Website experience reviews are not restricted only to customers who have completed an order.

### 4.13 Customer Profile and Wishlist

Customer account functionality includes:

- Profile management.
- Address-related functionality.
- Account settings.
- Wishlist management.
- Customer notification access.
- Order history.
- Customer support access.

### 4.14 Customer Location Display

The customer dashboard includes a locality display supported by a customer location API.

The audited implementation uses reverse geocoding through Nominatim / OpenStreetMap with caching.

The feature is intended to display a useful locality label rather than continuously track customer location.

Browser permission and OpenStreetMap attribution requirements should be respected.

### 4.15 Customer Analytics

Customer analytics are available through:

- `/user-analytics`
- `/api/customer/analytics`

The analytics module uses Pandas and NumPy for calculations and Chart.js for browser-side visualizations.

The available analytical areas include:

- Order trends.
- Spending trends.
- Summary KPIs.
- Payment-related visualizations.
- Product analytics.
- Category analytics.
- Subscription analytics.
- Recent order information.

Analytics are scoped to the authenticated customer and the records available for that account.

### 4.16 Administrator Analytics and PDF Reports

The administrator analytics module provides operational and business-level visibility.

It includes:

- Analytics dashboard.
- Live analytics API.
- Advanced analytics API.
- Business performance visualizations.
- PDF report generation.

Report generation uses ReportLab.

Administrative analytics endpoints must remain protected by admin authorization checks.

## 5. Technology Stack

| Layer | Technology | Purpose |
|---|---|---|
| Backend | Python | Application logic |
| Web framework | Flask | Routing, sessions, APIs and request handling |
| Templates | Jinja2 | Dynamic HTML rendering |
| Frontend | HTML5, CSS3, JavaScript | Customer and admin interfaces |
| Database | TiDB Cloud / MySQL-compatible | Persistent application data |
| Database driver | PyMySQL | Database connectivity |
| Authentication | Flask authentication and role checks | Account security |
| CSRF | Flask-WTF | Request protection |
| Payments | Razorpay | Online payment processing |
| Media storage | Cloudinary | Image and GIF storage |
| AI | Ollama | Local model inference |
| Analytics | Pandas, NumPy | Data processing |
| Charts | Chart.js | Interactive visualizations |
| PDF | ReportLab | Business reports and documents |
| Scheduling | APScheduler | Scheduled tasks |
| Production server | Gunicorn | Flask application serving |
| Hosting | Render | Application deployment |
| Version control | Git and GitHub | Source control |

## 6. System Architecture

```text
              CUSTOMER / ADMIN / DELIVERY PARTNER
                            |
                            v
                     Web Browser
                            |
                            v
                  Flask Application
                        app.py
                            |
           +----------------+----------------+
           |                |                |
           v                v                v
       Templates        Application       APIs
       Jinja2           Modules            JSON
           |                |
           +----------------+
                            |
          +-----------------+------------------+
          |                 |                  |
          v                 v                  v
       TiDB Cloud        Cloudinary         Ollama
       Database          Media Storage     Local AI
          |
          +-----------------------------------+
          |
          v
    Business Data
    - Users
    - Products
    - Carts
    - Orders
    - Payments
    - Inventory
    - Subscriptions
    - Reviews
    - Notifications
    - Birthday Gifts
    - Festival Campaigns

External Integrations
    |
    +---- Razorpay Payments and Refunds
    |
    +---- SMTP / Email Bridge
    |
    +---- Google OAuth (optional)
    |
    +---- OpenStreetMap / Nominatim
```

### Architecture principles

- Centralized Flask application logic.
- Separation of customer, admin, and delivery partner interfaces.
- Database-backed persistent business records.
- External integrations for payments, media, and AI.
- Environment-based configuration.
- Server-side validation for sensitive workflows.
- Reusable templates and supporting modules.

## 7. Database Design Overview

The application uses a MySQL-compatible relational database.

Important audited database areas include:

| Domain | Example tables |
|---|---|
| Identity | `users`, `addresses` |
| Catalogue | `products`, `categories`, `product_ingredients` |
| Cart | `carts`, `cart_items` |
| Wishlist | `wishlists`, `wishlist_items` |
| Orders | `orders`, `order_items` |
| Payments | `payments`, `inventory_movements` |
| Reviews | `reviews`, `review_likes`, `website_experience_reviews` |
| Promotions | `offers`, `offer_items`, `coupons` |
| Subscriptions | `subscription_plans`, `subscription_items`, `subscription_payments`, `subscription_deliveries` |
| Notifications | `notifications` |
| Customer support | `contact_messages` |
| AI | `kiyara_ai_conversations`, `kiyara_ai_memories`, `kiyara_ai_messages` |
| Birthday | `birthday_gift_settings`, `birthday_gift_claims`, `birthday_gift_events` |
| Delivery | `birthday_delivery_otps`, `birthday_greeting_deliveries` |
| Refunds | `razorpay_refunds`, `razorpay_webhook_events` |
| Delivery confirmation | `razorpay_delivery_confirmations` |
| Festival | `festival_campaigns`, `festival_campaign_media`, `festival_email_preferences`, `festival_email_deliveries` |

The exact schema, constraints, indexes, and migration state must be verified against the active database.

The application uses relational records to maintain associations between customers, orders, payments, subscriptions, and operational workflows.

**Database safety:** Production schema changes must be reviewed against the current database before execution. Do not treat this overview as an instruction to create or modify tables.

## 8. Important Application Routes

The following routes represent the major audited application areas. Route availability and authorization should always be verified against the current source code.

### Public and authentication

| Route | Purpose |
|---|---|
| `/` | Homepage |
| `/products` | Product catalogue |
| `/product/<slug>` | Product details |
| `/register` | Customer registration |
| `/login` | Login |
| `/logout` | Logout |
| `/forgot-password` | Password reset request |
| `/reset-password/<token>` | Password reset |
| `/login/google` | Google login |
| `/login/google/callback` | OAuth callback |
| `/health` | Health check |

### Customer

| Route | Purpose |
|---|---|
| `/user-dashboard` | Customer dashboard |
| `/cart` | Shopping cart |
| `/checkout` | Checkout and order creation |
| `/my-orders` | Order history |
| `/my-orders/<order_id>` | Order details |
| `/offers` | Customer offers |
| `/subscriptions` | Subscription management |
| `/wishlist` | Wishlist |
| `/profile` | Customer profile |
| `/settings` | Customer settings |
| `/notifications` | Customer notifications |
| `/my-website-review` | Website feedback |
| `/birthday-gift` | Birthday gift experience |
| `/user-analytics` | Customer analytics |
| `/contact` | Customer support |

### Customer APIs

| Route | Purpose |
|---|---|
| `/api/customer/location` | Customer locality |
| `/api/customer/analytics` | Customer analytics data |
| `/api/notifications/latest` | Latest notifications |
| `/api/pincode/<pin>` | Pincode lookup |
| `/api/kiyara/history` | AI conversation history |
| `/api/kiyara/chat` | AI chat |
| `/api/admin/analytics/live` | Admin live analytics |
| `/api/admin/analytics/advanced` | Advanced analytics |

### Payments and refunds

| Route | Purpose |
|---|---|
| `/razorpay/payment/<order_id>` | Payment page |
| `/razorpay/verify/<order_id>` | Payment verification |
| `/webhooks/razorpay/refunds` | Refund webhook |

### Administrator

| Route | Purpose |
|---|---|
| `/admin` | Admin dashboard |
| `/admin/orders` | Order management |
| `/admin/products` | Product management |
| `/admin/offers` | Offer management |
| `/admin/coupons` | Coupon management |
| `/admin/subscriptions` | Subscription management |
| `/admin/delivery-partners` | Delivery partner management |
| `/admin/birthday-gifts` | Birthday gift administration |
| `/admin/website-reviews` | Website feedback management |
| `/admin/notifications` | Admin notifications |
| `/admin/analytics` | Business analytics |
| `/admin/analytics/pdf` | PDF report |
| `/admin/festivetheme/` | Festival campaign management |

Additional admin routes support authorized product updates, order status changes, cancellation reviews, subscription approvals, delivery updates, and OTP workflows.

### Delivery partner

| Route | Purpose |
|---|---|
| `/delivery-partner` | Delivery dashboard |
| `/delivery-partner/claim/update` | Delivery claim update |
| `/delivery-partner/claim/request-handover-otp` | Request handover OTP |
| `/delivery-partner/claim/verify-handover-otp` | Verify handover OTP |

## 9. Security and Reliability

Security is an important part of the platform's design.

### Authentication and authorization

- Authentication for protected application areas.
- Role-based access checks.
- Separate customer, administrator, and delivery partner workflows.
- Protected administrative endpoints.

### Payment security

- Server-side Razorpay signature verification.
- Validation of payment and order associations.
- Webhook-based refund event handling.
- Separation of payment status and settlement status.

### Application security

- CSRF protection for supported state-changing forms.
- Server-side input validation.
- Environment-based secret management.
- Restricted upload extensions and file sizes.
- Avoidance of unnecessary sensitive logging.

### OTP security

- Expiry-based OTP verification.
- Limited verification attempts.
- Resend cooldown.
- HMAC-based verification for the Razorpay delivery confirmation workflow.

### Operational reliability

- Database-backed application records.
- Cloud media storage when configured.
- Cache invalidation for festival theme updates.
- Scheduled automation with duplicate-send considerations.
- Error logging and health-check support.

These safeguards describe the intended implementation and must be validated through tests and production monitoring.

## 10. Deployment and Hosting

The production application is hosted on Render.

**Production application:**  
https://kiyara-dairy.onrender.com

**Source repository:**  
https://github.com/nikhildeshmuk98/KIYARA_DAIRY

### Deployment stack

- Flask application.
- Gunicorn production server.
- Render hosting.
- TiDB Cloud database.
- Cloudinary media storage.
- Environment-based production configuration.

### Gunicorn command

```bash
gunicorn --workers 1 --threads 4 --timeout 180 app:app
```

### Build command

```bash
pip install -r requirements.txt
```

### Production deployment workflow

1. Review source code changes.
2. Run syntax checks and relevant tests.
3. Review Git changes.
4. Stage only intended files.
5. Commit the changes.
6. Push to the configured GitHub branch.
7. Verify the Render deployment.
8. Inspect deployment logs.
9. Verify application health.
10. Test approved production workflows.

A GitHub push is not, by itself, proof that a Render deployment has completed successfully.

## 11. Environment Configuration

The application uses environment variables to configure production and local integrations.

Important variable groups include:

**Flask and database**

```dotenv
SECRET_KEY=
DB_HOST=
DB_PORT=3306
DB_NAME=
DB_USER=
DB_PASSWORD=
DB_SSL_CA=
```

**Email**

```dotenv
MAIL_SERVER=
MAIL_PORT=
MAIL_USERNAME=
MAIL_PASSWORD=
MAIL_DEFAULT_SENDER=
SUPPORT_EMAIL=
```

**Google OAuth**

```dotenv
GOOGLE_CLIENT_ID=
GOOGLE_CLIENT_SECRET=
```

**Cloudinary**

```dotenv
CLOUDINARY_CLOUD_NAME=
CLOUDINARY_API_KEY=
CLOUDINARY_API_SECRET=
```

**Razorpay**

```dotenv
RAZORPAY_KEY_ID=
RAZORPAY_KEY_SECRET=
```

**KIYARA AI and optional email bridge**

```dotenv
KIYARA_OLLAMA_URL=
KIYARA_EMAIL_WEB_APP_URL=
KIYARA_API_TOKEN=
```

**Birthday automation**

```dotenv
BIRTHDAY_AUTOMATION_ENABLED=
```

These are configuration names only. Real values must be supplied through private environment configuration.

Never commit `.env`, credentials, private keys, customer records, or database backups.

## 12. Local Development Setup

The following instructions are for developers who want to work on a local development environment.

```powershell
cd "C:\Users\divya\Desktop\KIYARA_DAIRY"
```

Create a virtual environment:

```powershell
py -m venv .venv
```

Activate it:

```powershell
.\.venv\Scripts\Activate.ps1
```

Install dependencies:

```powershell
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

Configure local environment variables using `.env.example`.

Confirm the intended database and service configuration before starting the application.

For local development only:

```powershell
python app.py
```

Local testing should use a development database and test payment credentials rather than unintended production transactions.

## 13. Testing and Code Quality

Useful verification commands:

### Compile Python modules

```powershell
python -m py_compile app.py kiyara_ai.py ollama_secure_proxy.py birthday_scheduler.py festival_theme.py festival_email.py
```

### Run automated tests

```powershell
python -m pytest -q
```

### Check repository changes

```powershell
git status --short
```

### Check whitespace and patch errors

```powershell
git diff --check
```

### Review staged files

```powershell
git diff --cached --name-only
```

A successful syntax check confirms that Python files compile. It does not independently prove payment correctness, email delivery, database connectivity, browser compatibility, or complete production functionality.

Sensitive production workflows should be tested using approved test accounts and test transactions.

## 14. Project Structure

The repository contains the main application, supporting modules, templates, static assets, migrations, and tests.

```text
KIYARA_DAIRY/
│
├── app.py
├── kiyara_ai.py
├── ollama_secure_proxy.py
├── birthday_scheduler.py
│
├── festival_theme.py
├── festival_email.py
│
├── requirements.txt
├── Procfile
├── .env.example
├── README.md
│
├── migrations/
│   ├── 001_birthday_tables.sql
│   ├── 002_birthday_delivery_person.sql
│   ├── 003_delivery_partner_role.sql
│   ├── 004_birthday_partner_delivery.sql
│   ├── 005_birthday_greeting_tracking.sql
│   ├── 20261223_special_offers.sql
│   └── 20261231_festival_theme_system.sql
│
├── templates/
│   ├── base.html
│   ├── index.html
│   ├── admin/
│   ├── user/
│   ├── delivery_partner/
│   └── partials/
│
├── static/
│   ├── css/
│   ├── images/
│   ├── js/
│   └── uploads/
│
├── tests/
│
└── database_backups/
```

The structure above is an architectural overview. The actual repository may contain additional files and folders.

Private backups, temporary scripts, generated files, and local secrets must not be published as part of the application source.

## 15. Engineering Practices and Design Decisions

The project follows several important engineering principles:

1. **Separation of responsibilities:** Customer, admin, and delivery partner workflows are separated through routes, templates, and authorization checks.
2. **Server-side validation:** Sensitive payment, order, and OTP workflows are validated by the backend.
3. **Persistent storage:** Business records are stored in the relational database rather than relying on temporary application storage.
4. **External media storage:** Cloudinary is used for supported media uploads when configured.
5. **Environment-based configuration:** Credentials and environment-specific values are kept outside the source code.
6. **Incremental changes:** Existing application workflows should be preserved when new features are introduced.
7. **Database safety:** Schema changes should be reviewed before execution.
8. **Production verification:** Deployment status and application health should be checked separately from GitHub push status.
9. **Payment integrity:** Gateway payment results must be verified before treating an order as paid.
10. **Customer data protection:** Existing customer, order, payment, and inventory records must be protected during feature development.

## 16. Future Improvements

Potential areas for continued development include:

- Expanded automated testing and regression coverage.
- Improved order and delivery monitoring.
- More detailed inventory reporting.
- Advanced subscription analytics.
- Enhanced customer engagement dashboards.
- More granular operational audit logs.
- Expanded monitoring and error alerting.
- Improved AI support safeguards and service monitoring.
- Performance optimization for larger product catalogues.
- Automated integration testing for payment and refund workflows.

These are potential development directions, not claims that every item is already implemented.

## 17. Important Production Considerations

Before making production changes:

- Verify the target database.
- Review schema and migration requirements.
- Back up data before database writes.
- Avoid direct SQL updates unless specifically reviewed.
- Keep credentials out of Git.
- Use approved payment test transactions.
- Verify refund state with Razorpay.
- Check email provider delivery logs.
- Review scheduled automation and duplicate-send protection.
- Confirm deployment health after code changes.

Never run an unreviewed migration or destructive database command simply to make a user interface appear correct.

## 18. Project Summary

KIYARA Dairy is a full-stack dairy e-commerce and business operations platform built with Python and Flask.

It combines customer shopping, administrator operations, delivery workflows, payment processing, subscription management, inventory-related operations, customer engagement, analytics, and AI-powered assistance in one application.

The project demonstrates practical application development across:

- Backend engineering.
- Database design and integration.
- Frontend development.
- REST API development.
- Payment gateway integration.
- Webhook handling.
- Authentication and authorization.
- File and media management.
- Scheduled automation.
- Analytics and reporting.
- AI integration.
- Production deployment.

**KIYARA Dairy aims to make dairy business operations more organized, customer-friendly, and digitally connected through a unified web platform.**

---

*Documentation note: This README describes the architecture and features identified during the KIYARA project review. Verify the current repository, active database schema, configured integrations, and production deployment before treating any feature as independently production-tested.*