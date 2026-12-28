create table if not exists members(id serial primary key, name text unique not null);
create table if not exists investments(
  name text primary key, type text not null, institution text,
  invested numeric(14,2) default 0, current_value numeric(14,2) default 0,
  rate numeric(6,2) default 0, wht numeric(5,2) default 0,
  status text default 'Active', as_at date, note text);
create table if not exists tx(
  id serial primary key, kind text not null, member_id int references members(id),
  tx_date date not null, amount numeric(14,2) not null check(amount>0),
  ref text not null, comment text, status text default 'Unverified',
  void_reason text, created_by text, created_at timestamptz default now());
create unique index if not exists tx_ref on tx(ref) where void_reason is null;
create table if not exists statements(
  id serial primary key, source text, month text, filename text, data bytea,
  comment text, uploaded_by text, created_at timestamptz default now());
insert into investments(name,type,institution,rate,wht,note) values
 ('KCB account','Bank account','KCB',0,0,''),
 ('SBM account','Bank account','SBM',0,0,''),
 ('Stima Prime account','Bank account','Stima SACCO',0,0,''),
 ('Stima shares','SACCO','Stima SACCO',16,0,'FY2025 rate; confirm tax'),
 ('Stima deposits','SACCO','Stima SACCO',11,0,'FY2025 rate; confirm tax'),
 ('CIC MMF','Money market','CIC',8.4,15,'Rate at 11 Dec 2026'),
 ('APA MMF','Money market','APA (Apollo)',10.6,15,'Rate at 11 Dec 2026; check statement'),
 ('CIC Fixed Income','Fixed income','CIC',10.53,15,'Older listing; check statement'),
 ('Umoja stalls','Rental','SBM',0,0,'Rate = yearly rent / amount invested'),
 ('Member loans','Loan','KCB',0,0,'Enter loan rate')
on conflict do nothing;
