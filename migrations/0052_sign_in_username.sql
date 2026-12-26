-- The username the owner signs in with, beside their password (opportunity_app/accounts/auth.py).
--
-- user_credentials held only a password, looked up by the account's email. username is what the owner chose for the
-- sign-in page; '' means none was chosen, so an account registered by email still signs in with that email. Case is
-- ignored when it is compared, not when it is stored.
--
-- The column is added by a Python step (schema._apply_sign_in_username), guarded, so a crash before the migration is
-- marked cannot make the next start fail on a duplicate column.

SELECT 1;
